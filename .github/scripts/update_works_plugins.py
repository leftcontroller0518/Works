#!/usr/bin/env python3
"""Works README の Plugins / Fork 表を GitHub リポジトリと同期する。

方針:
- topic `ymm4-plugin` 付きの非 Fork リポジトリは Plugins 表へ掲載する。
- Fork リポジトリは自動判別して Fork 表へ掲載する。
  Fork 自体に topic が付いていても Plugins 表には入れない。
- 既存行の手書き情報は尊重して保持する。
  Plugins 表では「プラグイン名 / 種類 / 依頼者」、Fork 表では
  「プラグイン名 / 元制作者様 / PR」を保持する (空欄・"-" の PR は補完する)。
- topic が付いていない既存行 (Booth 限定品など) は削除せず保持する。
- 表示名などを固定したい場合は .github/plugins-metadata.json で上書きできる。
  除外は {"<repo>": {"exclude": true}}、Fork 表だけ除外する場合は
  {"<repo>": {"exclude_fork": true}} と書く。
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path


def env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


OWNER = os.environ.get("WORKS_OWNER", "leftcontroller0518")
TOPIC = os.environ.get("WORKS_TOPIC", "ymm4-plugin")
INCLUDE_FORKS = env_bool("WORKS_INCLUDE_FORKS", True)
README_PATH = Path(os.environ.get("WORKS_README", "README.md"))
METADATA_PATH = Path(os.environ.get("WORKS_METADATA", ".github/plugins-metadata.json"))
API = "https://api.github.com"

KIND_BY_TOPIC = [
    ("ymm4-video-effect", "映像エフェクト"),
    ("ymm4-audio-effect", "音声エフェクト"),
    ("ymm4-shape", "図形"),
    ("ymm4-easing", "イージング"),
    ("ymm4-tool", "ツール"),
    ("ymm4-plugin-lib", "ライブラリ"),
    ("ymm4-plugin-template", "テンプレート"),
    ("nocode", "ツール"),
]


def api_get(path: str, accept: str = "application/vnd.github+json"):
    req = urllib.request.Request(API + path, headers={"Accept": accept, "User-Agent": "works-plugin-sync"})
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            body = res.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    if accept.endswith("raw"):
        return body.decode("utf-8", "replace")
    return json.loads(body.decode("utf-8"))


def search_repos(query: str) -> list[dict]:
    repos: list[dict] = []
    page = 1
    while True:
        q = urllib.parse.quote(query)
        data = api_get(f"/search/repositories?q={q}&per_page=100&page={page}")
        items = data.get("items", []) if data else []
        repos.extend(items)
        if len(items) < 100:
            return repos
        page += 1


def fetch_topic_repos() -> list[dict]:
    # fork:true を付けないと検索結果から Fork が除外される。
    # Fork は後段で Fork 表へ振り分けるため、ここでは含めて取得する。
    return search_repos(f"user:{OWNER} topic:{TOPIC} fork:true")


def fetch_fork_repos() -> list[dict]:
    return search_repos(f"user:{OWNER} fork:only")


def repo_details(full_name: str) -> dict | None:
    return api_get(f"/repos/{full_name}")


def latest_tag(full_name: str) -> str | None:
    data = api_get(f"/repos/{full_name}/releases/latest")
    return data.get("tag_name") if data else None


GENERIC_TITLES = (
    "ビルド方法", "デバッグ方法", "使用方法", "使い方", "インストール",
    "導入方法", "コントリビューション", "contributing", "installation",
    "usage", "how to build", "readme", "overview", "概要", "はじめに",
    "getting started",
)


def readme_title(full_name: str) -> str | None:
    text = api_get(f"/repos/{full_name}/readme", accept="application/vnd.github.raw")
    if not text:
        return None
    for line in text.splitlines():
        m = re.match(r"^#\s+(.+?)\s*$", line)
        if m:
            title = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", m.group(1)).strip()
            title = re.sub(r"\s+for\s+YMM4$", "", title, flags=re.I)
            # 「ビルド方法」のような見出しはプラグイン名ではないので飛ばす。
            if title and not title.lower().startswith(GENERIC_TITLES):
                return title
    return None


def user_display_name(login: str) -> str:
    data = api_get(f"/users/{urllib.parse.quote(login)}")
    if data and data.get("name"):
        return str(data["name"]).strip() or login
    return login


def latest_pr_link(upstream_full_name: str) -> str | None:
    """upstream に対して OWNER が作成した最新の PR リンクを返す。"""
    query = f"repo:{upstream_full_name} type:pr author:{OWNER}"
    q = urllib.parse.quote(query)
    try:
        data = api_get(f"/search/issues?q={q}&sort=created&order=desc&per_page=1")
    except urllib.error.HTTPError as e:
        if e.code in {404, 422}:
            return None
        raise
    items = data.get("items", []) if data else []
    if not items:
        return None
    pr = items[0]
    return f"[#{pr['number']}]({pr['html_url']})"


def split_row(line: str) -> list[str]:
    cells = re.split(r"(?<!\\)\|", line.strip())
    if cells and cells[0] == "":
        cells = cells[1:]
    if cells and cells[-1] == "":
        cells = cells[:-1]
    return [c.strip().replace("\\|", "|") for c in cells]


def esc(text: str) -> str:
    return str(text).replace("|", "\\|")


def row_key(cells: list[str]) -> str | None:
    """リンク列からリポジトリ名を取り出す。GitHub 以外は URL そのものをキーにする。"""
    if len(cells) < 3:
        return None
    m = re.search(r"\((https?://[^)]+)\)", cells[2])
    if not m:
        return None
    url = m.group(1)
    gh = re.match(rf"https://github\.com/{re.escape(OWNER)}/([^/)]+)", url)
    return gh.group(1) if gh else url


def kind_for(repo: dict) -> str:
    topics = set(repo.get("topics") or [])
    for topic, kind in KIND_BY_TOPIC:
        if topic in topics:
            return kind
    return "ユーティリティ"


def find_table(lines: list[str], section: str, header_prefix: str):
    """指定セクション内の表を探し、(header_index, end_index, existing_rows) を返す。"""
    start = next((i for i, line in enumerate(lines) if line.strip() == section), None)
    if start is None:
        return None
    header = None
    for i in range(start + 1, len(lines)):
        if lines[i].startswith(header_prefix):
            header = i
            break
        if lines[i].startswith("## "):
            break
    if header is None:
        return start, None, []
    end = header + 2  # ヘッダー + 区切り行の次からデータ行
    while end < len(lines) and lines[end].startswith("|"):
        end += 1
    existing = [split_row(line) for line in lines[header + 2:end]]
    return header, end, existing


def merge_plugins(readme: str, repos: list[dict], tags: dict[str, str | None],
                  titles: dict[str, str | None], metadata: dict) -> tuple[str, list[str]]:
    lines = readme.splitlines()
    found = find_table(lines, "## Plugins", "|プラグイン|")
    if found is None or found[1] is None:
        raise SystemExit("README に '## Plugins' セクションの表が見つかりません")
    header, end, existing = found

    # Fork は Plugins 表には入れず、Fork 表へ振り分ける。
    by_name = {r["name"]: r for r in repos if not r.get("fork") and r["name"] != "Works"}
    notes: list[str] = []
    rows: list[list[str]] = []
    seen: set[str] = set()

    for cells in existing:
        key = row_key(cells)
        if key and metadata.get(key, {}).get("exclude"):
            notes.append(f"除外: {key}")
            continue
        if key in by_name:
            repo = by_name[key]
            seen.add(key)
            override = metadata.get(key, {})
            name = override.get("name", cells[0])
            kind = override.get("kind", cells[3] if len(cells) > 3 else kind_for(repo))
            requester = override.get("requester", cells[4] if len(cells) > 4 else "")
            tag = tags.get(key)
            ver = f"[{tag}]({repo['html_url']}/releases/latest)" if tag else \
                cells[1].replace(f"/{key}/latest)", f"/{key}/releases/latest)")
            rows.append([name, ver, f"[{key}]({repo['html_url']})", kind, requester])
        else:
            # topic 無しの既存行 (Booth 限定・手書き行) はそのまま保持
            kept = (cells + ["", "", "", "", ""])[:5]
            if key and "/" not in key:  # GitHub リポジトリ行だけ ver リンクの形を揃える
                kept[1] = kept[1].replace(f"/{key}/latest)", f"/{key}/releases/latest)")
            rows.append(kept)
            if key:
                notes.append(f"保持 (topic対象外): {key}")

    new_repos = [r for name, r in by_name.items()
                 if name not in seen and not metadata.get(name, {}).get("exclude")]
    for repo in sorted(new_repos, key=lambda r: r.get("created_at", "")):
        name_key = repo["name"]
        override = metadata.get(name_key, {})
        name = override.get("name") or titles.get(name_key) or name_key
        kind = override.get("kind") or kind_for(repo)
        requester = override.get("requester", "")
        tag = tags.get(name_key)
        ver = f"[{tag}]({repo['html_url']}/releases/latest)" if tag else "-"
        rows.append([name, ver, f"[{name_key}]({repo['html_url']})", kind, requester])
        notes.append(f"追加: {name_key} ({name} / {kind})")

    table = [lines[header], lines[header + 1]]
    table += ["|" + "|".join(esc(c) for c in row) + "|" for row in rows]
    out = lines[:header] + table + lines[end:]
    text = "\n".join(out) + ("\n" if readme.endswith("\n") else "")
    return text, notes


def fork_upstreams(detail: dict | None) -> tuple[dict | None, dict | None]:
    """(PR の宛先 upstream, 元リポジトリ) を返す。"""
    if not detail:
        return None, None
    parent = detail.get("parent")
    source = detail.get("source")
    return parent or source, source or parent


def merge_forks(readme: str, fork_repos: list[dict], details: dict[str, dict | None],
                titles: dict[str, str | None], author_names: dict[str, str],
                pr_links: dict[str, str | None], metadata: dict) -> tuple[str, list[str]]:
    lines = readme.splitlines()
    found = find_table(lines, "## Fork", "|プラグイン|元制作者様|リンク|PR|")

    if found is None:
        # Fork セクションが無ければ Plugins 表の直後に作る。
        plugins = find_table(lines, "## Plugins", "|プラグイン|")
        if plugins is None or plugins[1] is None:
            raise SystemExit("README に '## Plugins' セクションの表が見つかりません")
        insert_at = plugins[1]
        section = ["", "## Fork", "|プラグイン|元制作者様|リンク|PR|", "|-|-|-|-|"]
        lines = lines[:insert_at] + section + lines[insert_at:]
        found = find_table(lines, "## Fork", "|プラグイン|元制作者様|リンク|PR|")

    assert found is not None
    header, end, existing = found
    if end is None:
        # 見出しだけある場合は、その直後に表を作る。
        insert_at = header + 1
        table_head = ["|プラグイン|元制作者様|リンク|PR|", "|-|-|-|-|"]
        lines = lines[:insert_at] + table_head + lines[insert_at:]
        found = find_table(lines, "## Fork", "|プラグイン|元制作者様|リンク|PR|")
        assert found is not None and found[1] is not None
        header, end, existing = found

    by_name = {
        r["name"]: r
        for r in fork_repos
        if r.get("fork") and r["name"] != "Works"
        and not metadata.get(r["name"], {}).get("exclude")
        and not metadata.get(r["name"], {}).get("exclude_fork")
    }
    notes: list[str] = []
    rows: list[list[str]] = []
    seen: set[str] = set()

    def author_cell(repo_name: str) -> str:
        override = metadata.get(repo_name, {})
        if override.get("author"):
            return str(override["author"])
        _, original = fork_upstreams(details.get(repo_name))
        if not original:
            return "-"
        login = original["owner"]["login"]
        display = author_names.get(login) or login
        if not display.endswith("様"):
            display += "様"
        return f"[{display}](https://github.com/{login})"

    def pr_cell(repo_name: str) -> str:
        override = metadata.get(repo_name, {})
        if override.get("pr"):
            return str(override["pr"])
        return pr_links.get(repo_name) or "-"

    for cells in existing:
        key = row_key(cells)
        if key and (metadata.get(key, {}).get("exclude")
                    or metadata.get(key, {}).get("exclude_fork")):
            notes.append(f"Fork除外: {key}")
            continue
        if key in by_name:
            repo = by_name[key]
            seen.add(key)
            override = metadata.get(key, {})
            kept = (cells + ["", "", "", ""])[:4]
            name = override.get("name", kept[0])
            author = override.get("author") or (kept[1] if kept[1] not in {"", "-"} else author_cell(key))
            pr = override.get("pr") or (kept[3] if kept[3] not in {"", "-"} else pr_cell(key))
            rows.append([name, author, f"[{key}]({repo['html_url']})", pr])
        else:
            # 自動判別できなかった既存行も、手書き行として保持する。
            rows.append((cells + ["", "", "", ""])[:4])
            if key:
                notes.append(f"Fork保持 (自動判別対象外): {key}")

    new_repos = [r for name, r in by_name.items() if name not in seen]
    for repo in sorted(new_repos, key=lambda r: r.get("created_at", "")):
        name_key = repo["name"]
        override = metadata.get(name_key, {})
        name = override.get("name") or titles.get(name_key) or name_key
        rows.append([
            name,
            author_cell(name_key),
            f"[{name_key}]({repo['html_url']})",
            pr_cell(name_key),
        ])
        notes.append(f"Fork追加: {name_key} ({name})")

    table = [lines[header], lines[header + 1]]
    table += ["|" + "|".join(esc(c) for c in row) + "|" for row in rows]
    out = lines[:header] + table + lines[end:]
    text = "\n".join(out) + ("\n" if readme.endswith("\n") else "")
    return text, notes


def merge(readme: str, repos: list[dict], tags: dict[str, str | None],
          titles: dict[str, str | None], metadata: dict,
          fork_repos: list[dict] | None = None,
          fork_details: dict[str, dict | None] | None = None,
          fork_titles: dict[str, str | None] | None = None,
          author_names: dict[str, str] | None = None,
          pr_links: dict[str, str | None] | None = None) -> tuple[str, list[str]]:
    text, notes = merge_plugins(readme, repos, tags, titles, metadata)
    if fork_repos is not None:
        text, fork_notes = merge_forks(
            text,
            fork_repos,
            fork_details or {},
            fork_titles or {},
            author_names or {},
            pr_links or {},
            metadata,
        )
        notes.extend(fork_notes)

    # GITHUB_TOKEN での push は他ワークフローを起動しないため、更新日時もここで進める
    jst = timezone(timedelta(hours=9))
    now = datetime.now(jst).strftime("%Y-%m-%d %H:%M")
    text = re.sub(r"<!-- last_update -->.*?<!-- /last_update -->",
                  f"<!-- last_update -->{now}<!-- /last_update -->", text)
    return text, notes


def collect_forks(topic_repos: list[dict], metadata: dict):
    """Fork 候補と、表示に必要な詳細情報を集める。"""
    candidates: dict[str, dict] = {}
    details: dict[str, dict | None] = {}

    for repo in topic_repos:
        if repo.get("fork") and repo["name"] != "Works":
            candidates[repo["name"]] = repo
    for repo in fetch_fork_repos():
        if repo["name"] != "Works":
            candidates[repo["name"]] = repo

    # 検索に出ない Fork でも metadata で明示指定すれば拾えるようにする。
    for name, override in metadata.items():
        if override.get("include_fork") and name not in candidates:
            detail = repo_details(f"{OWNER}/{name}")
            if detail and detail.get("fork"):
                candidates[name] = detail
                details[name] = detail

    titles: dict[str, str | None] = {}
    author_names: dict[str, str] = {}
    pr_links: dict[str, str | None] = {}

    for name, repo in candidates.items():
        if metadata.get(name, {}).get("exclude") or metadata.get(name, {}).get("exclude_fork"):
            continue
        detail = details.get(name) or repo_details(repo["full_name"]) or repo
        details[name] = detail
        titles[name] = readme_title(repo["full_name"])

        upstream, original = fork_upstreams(detail)
        if original:
            login = original["owner"]["login"]
            if login not in author_names:
                author_names[login] = user_display_name(login)
        if upstream:
            pr_links[name] = latest_pr_link(upstream["full_name"])
        else:
            pr_links[name] = None

    return list(candidates.values()), details, titles, author_names, pr_links


def main() -> int:
    readme = README_PATH.read_text(encoding="utf-8")
    metadata = {}
    if METADATA_PATH.exists():
        metadata = json.loads(METADATA_PATH.read_text(encoding="utf-8"))

    repos = fetch_topic_repos()
    tags: dict[str, str | None] = {}
    titles: dict[str, str | None] = {}
    for repo in repos:
        if repo.get("fork") or repo["name"] == "Works":
            continue
        tags[repo["name"]] = latest_tag(repo["full_name"])
        titles[repo["name"]] = readme_title(repo["full_name"])

    if INCLUDE_FORKS:
        fork_repos, fork_details, fork_titles, author_names, pr_links = collect_forks(repos, metadata)
    else:
        fork_repos = fork_details = fork_titles = author_names = pr_links = None

    updated, notes = merge(
        readme, repos, tags, titles, metadata,
        fork_repos=fork_repos,
        fork_details=fork_details,
        fork_titles=fork_titles,
        author_names=author_names,
        pr_links=pr_links,
    )
    for note in notes:
        print(note)
    if updated != readme:
        README_PATH.write_text(updated, encoding="utf-8")
        print("README.md を更新しました")
    else:
        print("変更なし")
    return 0


if __name__ == "__main__":
    sys.exit(main())
