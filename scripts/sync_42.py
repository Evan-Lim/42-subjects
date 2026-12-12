import argparse
from collections import defaultdict
from datetime import datetime, timezone
import html
import json
import math
import os
from pathlib import Path
import re
import time
from urllib.parse import quote, urljoin, urlparse

from bs4 import BeautifulSoup
from pypdf import PdfReader
import requests

# --- Paths & Environment ---
ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
PROJECTS_DIR = ROOT_DIR / "projects"

try:
    from dotenv import load_dotenv
    load_dotenv(ROOT_DIR / ".env")
except ImportError:
    pass

API_PROJECTS_CACHE = DATA_DIR / "api_projects.json"
HOLY_GRAPH_CACHE = DATA_DIR / "holy_graph.json"
USER_PROGRESS_CACHE = DATA_DIR / "user_progress.json"
CATALOG_CACHE = DATA_DIR / "catalog.json"

INTRA_BASE = "https://projects.intra.42.fr"
API_BASE = "https://api.intra.42.fr"

CURSUS_ID = int(os.environ.get("FT_CURSUS_ID", "21"))  # 21 = 42cursus
ENGLISH_ONLY = True
INTRA_DELAY_SEC = 0.7
API_DELAY_SEC = 0.55
MAX_FILE_BYTES = 95 * 1024 * 1024  # Safely under GitHub's 100 MiB file limit

COMMON_CORE_CIRCLES = {
    "42cursus-libft": 0, "libft": 0,
    "42cursus-ft_printf": 1, "ft_printf": 1,
    "42cursus-get_next_line": 1, "get_next_line": 1,
    "born2beroot": 1,
    "42cursus-fdf": 2, "fdf": 2,
    "42cursus-fract-ol": 2, "fract-ol": 2,
    "so_long": 2, "pipex": 2, "minitalk": 2,
    "42cursus-push_swap": 2, "push_swap": 2,
    "exam-rank-02": 2,
    "42cursus-minishell": 3, "minishell": 3,
    "42cursus-philosophers": 3, "philosophers": 3,
    "exam-rank-03": 3,
    "netpractice": 4, "cub3d": 4, "minirt": 4,
    "cpp-module-00": 4, "cpp-module-01": 4, "cpp-module-02": 4,
    "cpp-module-03": 4, "cpp-module-04": 4,
    "exam-rank-04": 4,
    "cpp-module-05": 5, "cpp-module-06": 5, "cpp-module-07": 5,
    "cpp-module-08": 5, "cpp-module-09": 5,
    "inception": 5, "webserv": 5, "ft_irc": 5, "ft_containers": 5,
    "exam-rank-05": 5,
    "ft_transcendence": 6, "exam-rank-06": 6,
}

SKILL_TO_TRACK = [
    ("Security", "Cybersecurity"),
    ("Graphics", "Graphics & Gaming"),
    ("Web", "Web & Full-Stack"),
    ("Mobile", "Mobile Development"),
    ("DB & Data", "AI, ML & Data Science"),
    ("Artificial Intelligence", "AI, ML & Data Science"),
    ("Network & system administration", "DevOps, Cloud & Networking"),
    ("Unix", "Systems, Kernel & Low-Level"),
    ("Parallel computing", "Systems, Kernel & Low-Level"),
    ("Algorithms & AI", "Algorithms, Math & AI"),
    ("Functional programming", "Functional & Language Design"),
    ("Object-oriented programming", "OOP & Software Engineering"),
    ("Technology integration", "Applied Engineering & Integration"),
    ("Company experience", "Internships & Career"),
]

KEYWORD_TRACK_HINTS = [
    (r"kfs|kernel|malloc|nm|strace|woody|famine|pestilence|war|death|matt-daemon|taskmaster|dr-quine|libasm", "Systems, Kernel & Low-Level"),
    (r"cyber|snow-crash|rainfall|override|boot2root|darkly|ft_ssl|ft_shield|arachnida|stockholm|ft_otp|inquisitor", "Cybersecurity"),
    (r"docker|cloud|inception-of-things|bgp|badass|ft_ping|ft_traceroute|ft_nmap|roger-skyline|ft_malcolm", "DevOps, Cloud & Networking"),
    (r"matcha|camagru|hypertube|red-tetris|music-room|piscine-php|piscine-django|piscine-symfony|piscine-ruby", "Web & Full-Stack"),
    (r"rtv1|rt$|scop|humangl|mod1|ft_vox|doom-nukem|wolf3d|nibbler|bomberman|shaderpixel|42run|guimp|xv", "Graphics & Gaming"),
    (r"linear-regression|dslr|multilayer|gomoku|expert-system|n-puzzle|rubik|krpsim|matrix|ready-set-boole|computor|total-perspective|leaffliction|piscine-data|python-for-data", "AI, ML & Data Science"),
    (r"swifty|mobile|piscine-swift|piscine-android|piscine-flutter", "Mobile Development"),
    (r"ocaml|haskell|h42n42|ft_turing|abstract-vm|avaj-launcher|fix-me|swingy", "Functional & Language Design"),
    (r"internship|work-experience|startup|part-time|apprenticeship", "Internships & Career"),
]


# --- Utility Helpers ---
def clean_text(text):
    return re.sub(r"\s+", " ", text or "").strip()


def slugify_anchor(heading):
    anchor = re.sub(r"[^\w\s-]", "", heading.lower())
    return re.sub(r"\s+", "-", anchor.strip())


def load_json(path, default):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return default


def save_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def format_xp(val):
    if val is None or val == "":
        return "—"
    return f"{int(val):,} XP"


def progress_bar(done, total, width=20):
    if total <= 0:
        return "`[--------------------] 0% (0/0)`"
    ratio = max(0.0, min(1.0, done / total))
    filled = round(ratio * width)
    bar = "█" * filled + "░" * (width - filled)
    return f"`[{bar}] {ratio * 100:.1f}% ({done}/{total})`"


def is_login_redirect(resp):
    url = resp.url.lower()
    return any(tok in url for tok in ("sign_in", "signin.intra.42.fr", "auth.42.fr"))


# --- 1. 42 API v2 Client ---
def get_api_token(uid, secret):
    resp = requests.post(
        f"{API_BASE}/oauth/token",
        data={
            "grant_type": "client_credentials",
            "client_id": uid,
            "client_secret": secret,
        },
        timeout=20,
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def api_get_paginated(path, token, params=None):
    headers = {"Authorization": f"Bearer {token}"}
    results = []
    page = 1
    base_params = dict(params or {})

    while True:
        query = {**base_params, "page[size]": 100, "page[number]": page}
        resp = requests.get(f"{API_BASE}{path}", headers=headers, params=query, timeout=30)

        if resp.status_code == 429:
            wait = float(resp.headers.get("Retry-After", "2"))
            time.sleep(wait)
            continue

        resp.raise_for_status()
        batch = resp.json()
        if not batch:
            break
        results.extend(batch)
        if len(batch) < 100:
            break
        page += 1
        time.sleep(API_DELAY_SEC)

    return results


def pick_session(project):
    sessions = project.get("project_sessions") or []
    if not sessions:
        return {}
    global_sessions = [s for s in sessions if s.get("campus_id") is None]
    return global_sessions[-1] if global_sessions else sessions[-1]


def fetch_api_projects(token, cursus_id):
    raw_projects = api_get_paginated(f"/v2/cursus/{cursus_id}/projects", token)
    by_slug = {}

    for p in raw_projects:
        slug = p.get("slug")
        if not slug:
            continue
        sess = pick_session(p)
        skills = [s["name"] for s in (p.get("skills") or []) if s.get("name")]
        cursus_names = [c["name"] for c in (p.get("cursus") or []) if c.get("name")]
        difficulty = p.get("difficulty") if p.get("difficulty") is not None else sess.get("difficulty")

        by_slug[slug] = {
            "id": p.get("id"),
            "slug": slug,
            "name": p.get("name") or slug,
            "exam": bool(p.get("exam")),
            "difficulty": difficulty,
            "estimate_time": sess.get("estimate_time") or "",
            "solo": sess.get("solo"),
            "api_description": clean_text(sess.get("description") or ""),
            "skills": skills,
            "cursus": cursus_names,
        }
    return by_slug


def fetch_user_progress(token, login, cursus_id):
    """Fetch personal completion status and marks from /v2/users/{login}/projects_users."""
    raw = api_get_paginated(f"/v2/users/{quote(login)}/projects_users", token)
    by_slug = {}

    for pu in raw:
        proj = pu.get("project") or {}
        slug = proj.get("slug")
        if not slug:
            continue

        cursus_ids = pu.get("cursus_ids") or []
        if cursus_ids and cursus_id not in cursus_ids:
            continue

        entry = {
            "id": pu.get("id"),
            "slug": slug,
            "status": pu.get("status") or "",
            "validated": pu.get("validated?"),
            "final_mark": pu.get("final_mark"),
            "occurrence": pu.get("occurrence", 0),
            "marked_at": pu.get("marked_at") or "",
            "updated_at": pu.get("updated_at") or "",
        }

        prev = by_slug.get(slug)
        if not prev:
            by_slug[slug] = entry
        else:
            prev_rank = (1 if prev["validated"] is True else 0, prev["marked_at"], prev["updated_at"])
            curr_rank = (1 if entry["validated"] is True else 0, entry["marked_at"], entry["updated_at"])
            if curr_rank >= prev_rank:
                by_slug[slug] = entry

    return by_slug


# --- 2. Holy Graph Fetcher & Dependency Parser ---
def make_intra_session(cookie):
    s = requests.Session()
    for domain in ("projects.intra.42.fr", "cdn.intra.42.fr", ".intra.42.fr"):
        s.cookies.set("_intra_42_session_production", cookie, domain=domain)
    s.headers.update({"User-Agent": "Mozilla/5.0"})
    return s


def fetch_holy_graph_nodes(intra_session, cursus_id):
    resp = intra_session.get(f"{INTRA_BASE}/projects/graph", timeout=20)
    if is_login_redirect(resp):
        raise RuntimeError(f"Intra session expired/invalid (redirected to {resp.url}). Refresh INTRA_SESSION in .env.")
    if resp.status_code != 200:
        print(f"[WARN] Holy Graph page returned HTTP {resp.status_code}.")
        return {}

    m = re.search(r'(/project_data\.json[^"\'\s<>]*)', resp.text)
    if not m:
        print("[WARN] project_data.json URL not found in graph HTML.")
        return {}

    graph_url = urljoin(INTRA_BASE, html.unescape(m.group(1)))
    graph_url = re.sub(r"cursus_id=\d+", f"cursus_id={cursus_id}", graph_url)

    g_resp = intra_session.get(graph_url, timeout=30)
    if g_resp.status_code != 200:
        print(f"[WARN] Holy Graph JSON returned HTTP {g_resp.status_code}.")
        return {}

    nodes = {}
    for item in g_resp.json():
        slug = item.get("slug")
        if not slug:
            continue
        nodes[slug] = {
            "id": item.get("id"),
            "project_id": item.get("project_id"),
            "name": item.get("name") or slug,
            "slug": slug,
            "x": item.get("x"),
            "y": item.get("y"),
            "kind": item.get("kind") or "",
            "difficulty": item.get("difficulty"),
            "state": item.get("state") or "",
            "rules": clean_text(item.get("rules") or ""),
            "parent_id": item.get("parent_id"),
            "by": item.get("by") or [],
        }
    return nodes


def build_dependency_maps(graph_nodes):
    """Parse prerequisite parent links and downstream unlocked children from Holy Graph nodes."""
    id_to_slug = {}
    for slug, node in graph_nodes.items():
        if node.get("id") is not None:
            id_to_slug[str(node["id"])] = slug
        if node.get("project_id") is not None:
            id_to_slug[str(node["project_id"])] = slug

    parents_map = defaultdict(set)
    children_map = defaultdict(set)

    for slug, node in graph_nodes.items():
        raw_parent_ids = []

        if node.get("parent_id") is not None:
            raw_parent_ids.append(node["parent_id"])

        for edge in node.get("by") or []:
            if isinstance(edge, dict):
                pid = edge.get("parent_id") or edge.get("project_id") or edge.get("id")
                if pid is not None:
                    raw_parent_ids.append(pid)
            elif isinstance(edge, (int, str)):
                raw_parent_ids.append(edge)

        for pid in raw_parent_ids:
            parent_slug = id_to_slug.get(str(pid))
            if parent_slug and parent_slug != slug:
                parents_map[slug].add(parent_slug)
                children_map[parent_slug].add(slug)

    return (
        {k: sorted(v) for k, v in parents_map.items()},
        {k: sorted(v) for k, v in children_map.items()},
    )


def build_circle_radius_table(graph_nodes):
    origin_node = graph_nodes.get("42cursus-libft") or graph_nodes.get("libft")
    if not origin_node or origin_node.get("x") is None or origin_node.get("y") is None:
        return None, {}

    ox, oy = float(origin_node["x"]), float(origin_node["y"])
    circle_radii = defaultdict(list)

    for slug, circle in COMMON_CORE_CIRCLES.items():
        node = graph_nodes.get(slug)
        if node and node.get("x") is not None and node.get("y") is not None:
            r = math.hypot(float(node["x"]) - ox, float(node["y"]) - oy)
            circle_radii[circle].append(r)

    avg_radii = {c: sum(vals) / len(vals) for c, vals in circle_radii.items() if vals}
    return (ox, oy), avg_radii


def classify_project(slug, api_meta, graph_node, graph_origin, circle_radii):
    if slug in COMMON_CORE_CIRCLES:
        c = COMMON_CORE_CIRCLES[slug]
        return ("common_core", f"Circle {c:02d}")

    if graph_node and graph_origin and circle_radii:
        gx, gy = graph_node.get("x"), graph_node.get("y")
        max_cc_radius = max(circle_radii.values(), default=0)
        if gx is not None and gy is not None and max_cc_radius > 0:
            r = math.hypot(float(gx) - graph_origin[0], float(gy) - graph_origin[1])
            if r <= max_cc_radius * 1.04:
                nearest_circle = min(circle_radii, key=lambda c: abs(circle_radii[c] - r))
                return ("common_core", f"Circle {nearest_circle:02d}")

    kind = (graph_node or {}).get("kind", "").lower()
    if any(k in kind for k in ("internship", "part_time", "work")):
        return ("outer_core", "Internships & Career")

    haystack = f"{slug} {api_meta.get('name', '')}".lower()
    for pattern, track in KEYWORD_TRACK_HINTS:
        if re.search(pattern, haystack):
            return ("outer_core", track)

    skills = set(api_meta.get("skills") or [])
    for skill_name, track in SKILL_TO_TRACK:
        if skill_name in skills:
            return ("outer_core", track)

    return ("outer_core", "General & Specialized Outer Core")


# --- 3. Intra PDF Scraping & Cover Extraction ---
def scrape_intra_page(intra_session, slug):
    url = f"{INTRA_BASE}/projects/{slug}"
    resp = intra_session.get(url, timeout=20)
    if is_login_redirect(resp):
        raise RuntimeError(f"Intra session expired/invalid (redirected to {resp.url}). Refresh INTRA_SESSION in .env.")
    if resp.status_code != 200:
        return None

    soup = BeautifulSoup(resp.text, "html.parser")
    desc_blocks = [
        clean_text(el.get_text(" ", strip=True))
        for el in soup.select(".project-desc-item, .project-description")
        if clean_text(el.get_text())
    ]

    attachment_links = soup.select(".project-attachments-list a[href], .project-attachment-item a[href]")
    pdf_urls = {
        urljoin(url, a["href"])
        for a in attachment_links
        if ".pdf" in a["href"].lower()
    }
    if not pdf_urls:
        pdf_urls = {
            urljoin(url, a["href"])
            for a in soup.find_all("a", href=True)
            if ".pdf" in a["href"].lower() and "cdn.intra.42.fr" in a["href"].lower()
        }

    if ENGLISH_ONLY:
        en_pdfs = {u for u in pdf_urls if "en.subject.pdf" in u.lower()}
        pdf_urls = en_pdfs or pdf_urls

    return {
        "intra_description": "\n\n".join(dict.fromkeys(desc_blocks)),
        "pdf_urls": sorted(pdf_urls),
    }


def download_pdf(pdf_url, dest, intra_cookie, slug):
    """Download a PDF from cdn.intra.42.fr using the authenticated Intra session cookie."""
    if dest.exists() and dest.stat().st_size > 0:
        return True

    r = requests.get(
        pdf_url,
        cookies={"_intra_42_session_production": intra_cookie},
        timeout=30,
    )
    if r.status_code != 200:
        print(f"  [ERR HTTP {r.status_code}] {slug} -> {pdf_url}")
        return False
    if len(r.content) > MAX_FILE_BYTES:
        print(f"  [SKIP >95MB] {slug}/{dest.name} ({len(r.content)} bytes)")
        return False
    if not r.content.startswith(b"%PDF"):
        print(f"  [SKIP non-PDF] {slug}/{dest.name} ({r.headers.get('Content-Type')})")
        return False

    dest.write_bytes(r.content)
    return True


def extract_pdf_details(pdf_path):
    try:
        reader = PdfReader(str(pdf_path))
        text = "\n".join((page.extract_text() or "") for page in reader.pages[:2])
    except Exception:
        return "", ""

    version_match = re.search(r"Version:\s*([^\n]+)", text, re.IGNORECASE)
    version = clean_text(version_match.group(1)) if version_match else ""

    summary_match = re.search(
        r"Summary:\s*(.+?)(?:\n\s*Version:|\n\s*Contents|\n\s*Chapter\s+I|\Z)",
        text,
        re.IGNORECASE | re.DOTALL,
    )
    summary = clean_text(summary_match.group(1)) if summary_match else ""
    return summary, version


# --- 4. Status Formatting & Markdown Rendering ---
def compute_status(slug, user_progress, graph_node):
    """Return dict describing personal status badge, icon, and score."""
    pu = user_progress.get(slug)
    if pu:
        validated = pu.get("validated")
        mark = pu.get("final_mark")
        status = (pu.get("status") or "").lower()
        attempts = (pu.get("occurrence") or 0) + 1
        marked_date = (pu.get("marked_at") or "")[:10]

        if validated is True:
            return {
                "code": "validated",
                "icon": "✅",
                "label": "✅ Validated",
                "score": f"**{mark}%**" if mark is not None else "—",
                "mark_num": mark,
                "attempts": attempts,
                "marked_date": marked_date,
            }
        if validated is False and status == "finished":
            return {
                "code": "failed",
                "icon": "❌",
                "label": "❌ Failed",
                "score": f"{mark}%" if mark is not None else "—",
                "mark_num": mark,
                "attempts": attempts,
                "marked_date": marked_date,
            }
        if status == "waiting_for_correction":
            return {
                "code": "waiting",
                "icon": "⏳",
                "label": "⏳ Awaiting Eval",
                "score": "—",
                "mark_num": None,
                "attempts": attempts,
                "marked_date": "",
            }
        if status in ("in_progress", "searching_a_group", "creating_group", "parent"):
            return {
                "code": "in_progress",
                "icon": "🚧",
                "label": "🚧 In Progress",
                "score": "—",
                "mark_num": None,
                "attempts": attempts,
                "marked_date": "",
            }
        return {
            "code": "other",
            "icon": "🔹",
            "label": f"🔹 {status.replace('_', ' ').title()}",
            "score": f"{mark}%" if mark is not None else "—",
            "mark_num": mark,
            "attempts": attempts,
            "marked_date": marked_date,
        }

    graph_state = (graph_node or {}).get("state", "").lower()
    if graph_state == "available":
        return {"code": "available", "icon": "🔓", "label": "🔓 Available", "score": "—", "mark_num": None, "attempts": 0, "marked_date": ""}
    if graph_state == "unavailable":
        return {"code": "locked", "icon": "🔒", "label": "🔒 Locked", "score": "—", "mark_num": None, "attempts": 0, "marked_date": ""}
    return {"code": "not_started", "icon": "⬜", "label": "⬜ Not Started", "score": "—", "mark_num": None, "attempts": 0, "marked_date": ""}


def format_dep_link(dep_slug, records_by_slug, graph_nodes, relative_prefix):
    if dep_slug in records_by_slug:
        rec = records_by_slug[dep_slug]
        return f"{rec['status']['icon']} [{rec['name']}]({relative_prefix}{quote(dep_slug)}/README.md)"
    name = (graph_nodes.get(dep_slug) or {}).get("name") or dep_slug
    return f"🔗 [{name}]({INTRA_BASE}/projects/{quote(dep_slug)})"


def write_project_readme(proj_dir, rec, records_by_slug, graph_nodes):
    intra_url = f"{INTRA_BASE}/projects/{rec['slug']}"
    skills_str = ", ".join(f"`{s}`" for s in rec["skills"]) if rec["skills"] else "—"
    cursus_str = ", ".join(rec["cursus"]) if rec["cursus"] else f"Cursus {CURSUS_ID}"
    mode = "Solo" if rec["solo"] is True else ("Group" if rec["solo"] is False else "—")
    section_label = (
        f"Common Core — {rec['group_label']}"
        if rec["group_type"] == "common_core"
        else f"Outer Core — {rec['group_label']}"
    )
    st = rec["status"]

    lines = [
        f"# {rec['name']}",
        "",
        "[← Back to 42 Archive Index](../../README.md)",
        "",
        "| Field | Value |",
        "| :--- | :--- |",
        f"| **My Status** | {st['label']} |",
        f"| **Final Score** | {st['score']} |",
        f"| **Attempts / Marked** | {st['attempts'] if st['attempts'] else '—'} / {st['marked_date'] or '—'} |",
        f"| **Slug** | `{rec['slug']}` |",
        f"| **Track / Rank** | {section_label} |",
        f"| **Cursus** | {cursus_str} |",
        f"| **XP** | {format_xp(rec['difficulty'])} |",
        f"| **Format** | {mode}{' (Exam)' if rec['exam'] else ''} |",
        f"| **Estimated Duration** | {rec['estimate_time'] or '—'} |",
        f"| **Subject Version** | {rec['version'] or '—'} |",
        f"| **42 Skills** | {skills_str} |",
        f"| **Intra Page** | [{rec['slug']}]({intra_url}) |",
        "",
        "## Holy Graph Dependencies",
        "",
    ]

    if rec["parents"]:
        lines.append("**Prerequisites (Required Before Starting):**")
        for p_slug in rec["parents"]:
            lines.append(f"- {format_dep_link(p_slug, records_by_slug, graph_nodes, '../')}")
        lines.append("")
    else:
        lines += ["**Prerequisites:** None (entry-level node)", ""]

    if rec["children"]:
        lines.append("**Unlocks (Downstream Projects):**")
        for c_slug in rec["children"]:
            lines.append(f"- {format_dep_link(c_slug, records_by_slug, graph_nodes, '../')}")
        lines.append("")
    else:
        lines += ["**Unlocks:** Terminal node", ""]

    if rec["graph_rules"]:
        lines += [f"> **Holy Graph Rule:** {rec['graph_rules']}", ""]

    desc = rec["intra_description"] or rec["api_description"]
    if desc:
        lines += ["## Description", "", desc, ""]

    if rec["pdf_summary"]:
        lines += ["## Subject Summary", "", rec["pdf_summary"], ""]

    lines += ["## Subject Files", ""]
    if rec["downloaded_files"]:
        for fname in rec["downloaded_files"]:
            lines.append(f"- [{fname}](./{quote(fname)})")
    else:
        lines.append("- _No PDF attachment cached (exam or restricted project)._")

    proj_dir.mkdir(parents=True, exist_ok=True)
    (proj_dir / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def render_table(rows, records_by_slug, graph_nodes):
    lines = [
        "| Status | Project | Score | XP | Prerequisites | PDF | Summary |",
        "| :--- | :--- | :---: | :---: | :--- | :---: | :--- |",
    ]
    for r in rows:
        proj_link = f"[{r['name']}](./projects/{quote(r['slug'])}/README.md)"
        pdf_link = (
            f"[PDF](./projects/{quote(r['slug'])}/{quote(r['primary_pdf'])})"
            if r["primary_pdf"]
            else "—"
        )
        if r["parents"]:
            prereqs = ", ".join(
                format_dep_link(p, records_by_slug, graph_nodes, "./projects/")
                for p in r["parents"][:3]
            )
            if len(r["parents"]) > 3:
                prereqs += f" (+{len(r['parents']) - 3})"
        else:
            prereqs = "—"

        blurb = r["pdf_summary"] or r["intra_description"] or r["api_description"] or "—"
        blurb = (blurb[:95] + "…") if len(blurb) > 95 else blurb
        blurb = blurb.replace("|", "\\|").replace("\n", " ")

        lines.append(
            f"| {r['status']['label']} | {proj_link} | {r['status']['score']} | "
            f"{format_xp(r['difficulty'])} | {prereqs} | {pdf_link} | {blurb} |"
        )
    return lines


def write_root_readme(records, records_by_slug, graph_nodes, login):
    cc_records = [r for r in records if r["group_type"] == "common_core"]
    oc_records = [r for r in records if r["group_type"] != "common_core"]

    cc_done = [r for r in cc_records if r["status"]["code"] == "validated"]
    oc_done = [r for r in oc_records if r["status"]["code"] == "validated"]
    active = [r for r in records if r["status"]["code"] in ("in_progress", "waiting")]

    scored = [r["status"]["mark_num"] for r in records if r["status"]["code"] == "validated" and r["status"]["mark_num"] is not None]
    avg_score = f"{sum(scored) / len(scored):.1f}%" if scored else "—"
    synced_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    cc_groups = defaultdict(list)
    oc_groups = defaultdict(list)
    for rec in records:
        if rec["group_type"] == "common_core":
            cc_groups[rec["group_label"]].append(rec)
        else:
            oc_groups[rec["group_label"]].append(rec)

    lines = [
        "# 42 Curriculum Archive & Progress Tracker",
        "",
        "| Metric | Value |",
        "| :--- | :--- |",
        f"| **Cadet** | `{login or 'N/A'}` |",
        f"| **Common Core Progress** | {progress_bar(len(cc_done), len(cc_records))} |",
        f"| **Outer Core Validated** | **{len(oc_done)}** / {len(oc_records)} |",
        f"| **Active Projects** | **{len(active)}** |",
        f"| **Average Score (Validated)** | **{avg_score}** |",
        f"| **Last Synced** | {synced_at} |",
        "",
    ]

    if active:
        lines += ["## Currently In Progress", ""]
        lines += render_table(sorted(active, key=lambda r: r["name"].lower()), records_by_slug, graph_nodes)
        lines.append("")

    lines += [
        "## Table of Contents",
        "",
        "- [Common Core](#common-core)",
    ]
    for circle in sorted(cc_groups.keys()):
        done_c = sum(1 for r in cc_groups[circle] if r["status"]["code"] == "validated")
        heading = f"{circle} ({done_c}/{len(cc_groups[circle])} validated)"
        lines.append(f"  - [{heading}](#{slugify_anchor(heading)})")

    lines.append("- [Outer Core Specializations](#outer-core-specializations)")
    for track in sorted(oc_groups.keys()):
        done_t = sum(1 for r in oc_groups[track] if r["status"]["code"] == "validated")
        heading = f"{track} ({done_t}/{len(oc_groups[track])} validated)"
        lines.append(f"  - [{heading}](#{slugify_anchor(heading)})")

    lines += ["", "---", "", "## Common Core", ""]
    for circle in sorted(cc_groups.keys()):
        rows = sorted(cc_groups[circle], key=lambda r: (r["exam"], r["name"].lower()))
        done_c = sum(1 for r in rows if r["status"]["code"] == "validated")
        lines += [f"### {circle} ({done_c}/{len(rows)} validated)", ""]
        lines += render_table(rows, records_by_slug, graph_nodes)
        lines.append("")

    lines += ["---", "", "## Outer Core Specializations", ""]
    status_priority = {"in_progress": 0, "waiting": 0, "validated": 1, "failed": 2, "available": 3, "not_started": 4, "locked": 5}
    for track in sorted(oc_groups.keys()):
        rows = sorted(
            oc_groups[track],
            key=lambda r: (status_priority.get(r["status"]["code"], 9), -(r["difficulty"] or 0), r["name"].lower()),
        )
        done_t = sum(1 for r in rows if r["status"]["code"] == "validated")
        lines += [f"### {track} ({done_t}/{len(rows)} validated)", ""]
        lines += render_table(rows, records_by_slug, graph_nodes)
        lines.append("")

    (ROOT_DIR / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


# --- 5. Orchestration ---
def run_pipeline(mode):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)

    ft_uid = os.environ.get("FT_UID", "")
    ft_secret = os.environ.get("FT_SECRET", "")
    ft_login = os.environ.get("FT_LOGIN", "")
    intra_cookie = os.environ.get("INTRA_SESSION", "")

    if mode in ("full", "scores"):
        if not (ft_uid and ft_secret and ft_login):
            raise SystemExit("Set FT_UID, FT_SECRET, and FT_LOGIN in .env or environment.")
        print("Authenticating with 42 API v2...")
        token = get_api_token(ft_uid, ft_secret)

        print(f"Fetching cursus {CURSUS_ID} projects...")
        api_projects = fetch_api_projects(token, CURSUS_ID)
        save_json(API_PROJECTS_CACHE, api_projects)

        print(f"Fetching personal project scores for {ft_login}...")
        user_progress = fetch_user_progress(token, ft_login, CURSUS_ID)
        save_json(USER_PROGRESS_CACHE, user_progress)
    else:
        api_projects = load_json(API_PROJECTS_CACHE, {})
        user_progress = load_json(USER_PROGRESS_CACHE, {})
        if not api_projects:
            raise SystemExit("No cached data/api_projects.json found. Run --mode full first.")

    if mode == "full":
        if not intra_cookie:
            raise SystemExit("Set INTRA_SESSION for --mode full (or use --mode scores for API-only sync).")
        intra_session = make_intra_session(intra_cookie)
        print("Fetching Holy Graph (project_data.json)...")
        graph_nodes = fetch_holy_graph_nodes(intra_session, CURSUS_ID)
        if graph_nodes:
            save_json(HOLY_GRAPH_CACHE, graph_nodes)
        else:
            graph_nodes = load_json(HOLY_GRAPH_CACHE, {})
    else:
        intra_session = None
        graph_nodes = load_json(HOLY_GRAPH_CACHE, {})

    catalog = load_json(CATALOG_CACHE, {})
    parents_map, children_map = build_dependency_maps(graph_nodes)
    graph_origin, circle_radii = build_circle_radius_table(graph_nodes)

    slugs = sorted(api_projects.keys())
    total_pdfs = 0

    if mode == "full":
        for i, slug in enumerate(slugs, 1):
            api_meta = api_projects[slug]
            graph_node = graph_nodes.get(slug)
            group_type, _ = classify_project(slug, api_meta, graph_node, graph_origin, circle_radii)

            if graph_nodes and slug not in graph_nodes and group_type != "common_core" and slug not in user_progress:
                continue

            try:
                scraped = scrape_intra_page(intra_session, slug)
                if not scraped:
                    print(f"[{i}/{len(slugs)}] SKIP {slug} (not accessible)")
                    continue

                proj_dir = PROJECTS_DIR / slug
                proj_dir.mkdir(parents=True, exist_ok=True)

                downloaded = []
                for pdf_url in scraped["pdf_urls"]:
                    fname = Path(urlparse(pdf_url).path).name or "subject.pdf"
                    dest = proj_dir / fname
                    if download_pdf(pdf_url, dest, intra_cookie, slug):
                        downloaded.append(fname)

                total_pdfs += len(downloaded)
                primary = next((f for f in downloaded if "en.subject" in f.lower()), downloaded[0] if downloaded else "")
                pdf_summary, pdf_version = extract_pdf_details(proj_dir / primary) if primary else ("", "")

                catalog[slug] = {
                    "intra_description": scraped["intra_description"],
                    "downloaded_files": downloaded,
                    "primary_pdf": primary,
                    "pdf_summary": pdf_summary,
                    "version": pdf_version,
                }
                print(f"[{i}/{len(slugs)}] OK {slug} ({len(downloaded)} PDF)")
            except RuntimeError:
                raise
            except Exception as exc:
                print(f"[{i}/{len(slugs)}] FAIL {slug}: {exc}")

            time.sleep(INTRA_DELAY_SEC)

        save_json(CATALOG_CACHE, catalog)

    # Assemble unified records for rendering
    records = []
    for slug in slugs:
        api_meta = api_projects[slug]
        graph_node = graph_nodes.get(slug)
        group_type, group_label = classify_project(slug, api_meta, graph_node, graph_origin, circle_radii)

        if slug not in catalog and slug not in user_progress and group_type != "common_core":
            continue

        cat = catalog.get(slug, {})
        difficulty = api_meta["difficulty"] if api_meta["difficulty"] is not None else (graph_node or {}).get("difficulty")

        records.append({
            **api_meta,
            "difficulty": difficulty,
            "group_type": group_type,
            "group_label": group_label,
            "status": compute_status(slug, user_progress, graph_node),
            "parents": parents_map.get(slug, []),
            "children": children_map.get(slug, []),
            "graph_rules": (graph_node or {}).get("rules", ""),
            "intra_description": cat.get("intra_description", ""),
            "downloaded_files": cat.get("downloaded_files", []),
            "primary_pdf": cat.get("primary_pdf", ""),
            "pdf_summary": cat.get("pdf_summary", ""),
            "version": cat.get("version", ""),
        })

    records_by_slug = {r["slug"]: r for r in records}

    for rec in records:
        write_project_readme(PROJECTS_DIR / rec["slug"], rec, records_by_slug, graph_nodes)

    write_root_readme(records, records_by_slug, graph_nodes, ft_login)
    pdf_msg = f", {total_pdfs} PDFs verified" if mode == "full" else ""
    print(f"Rendered {len(records)} project READMEs and root README.md (mode={mode}{pdf_msg}).")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sync 42 subjects, Holy Graph dependencies, and personal scores.")
    parser.add_argument("--mode", choices=["full", "scores", "render"], default="full")
    args = parser.parse_args()
    run_pipeline(args.mode)
