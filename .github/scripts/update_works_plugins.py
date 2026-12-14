#!/usr/bin/env python3
"""Works README の Plugins 表を、topic `ymm4-plugin` 付きリポジトリと同期する。

方針:
- 既存行の「プラグイン名 / 種類 / 依頼者」は手書き情報を尊重して保持する。
- topic 付きリポジトリは最新リリースのタグで ver 列を更新し、未掲載なら末尾に追加する。
- topic が付いていない既存行 (Booth 限定品など) は削除せず保持する。
  消したい行は .github/plugins-metadata.json に {"<repo>": {"exclude": true}} と書く。
- 表示名・種類・依頼者を固定したい場合は plugins-metadata.json で上書きできる。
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

OWNER = os.environ.get("WORKS_OWNER", "leftcontroller0518")
TOPIC = os.environ.get("WORKS_TOPIC", "ymm4-plugin")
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


def fetch_topic_repos() -> list[dict]:
    repos: list[dict] = []
    page = 1
    while True:
        q = urllib.parse.quote(f"user:{OWNER} topic:{TOPIC}")
        data = api_get(f"/search/repositories?q={q}&per_page=100&page={page}")
        items = data.get("items", []) if data else []
        repos.extend(items)
        if len(items) < 100:
            return repos
        page += 1


def latest_tag(full_name: str) -> str | None:
    data = api_get(f"/repos/{full_name}/releases/latest")
    return data.get("tag_name") if data else None


def readme_title(full_name: str) -> str | None:
    text = api_get(f"/repos/{full_name}/readme", accept="application/vnd.github.raw")
    if not text:
        return None
    for line in text.splitlines():
        m = re.match(r"^#\s+(.+?)\s*$", line)
        if m:
            title = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", m.group(1)).strip()
            title = re.sub(r"\s+for\s+YMM4$", "", title, flags=re.I)
            return title or None
    return None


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


def merge(readme: str, repos: list[dict], tags: dict[str, str | None],
          titles: dict[str, str | None], metadata: dict) -> tuple[str, list[str]]:
    lines = readme.splitlines()
    # Plugins セクションの表 (ヘッダー行〜空行) を特定する
    start = next((i for i, l in enumerate(lines) if l.strip() == "## Plugins"), None)
    if start is None:
        raise SystemExit("README に '## Plugins' セクションが見つかりません")
    header = next(i for i in range(start, len(lines)) if lines[i].startswith("|プラグイン|"))
    end = header + 2  # ヘッダー + 区切り行の次からデータ行
    while end < len(lines) and lines[end].startswith("|"):
        end += 1
    existing = [split_row(l) for l in lines[header + 2:end]]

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

    # GITHUB_TOKEN での push は他ワークフローを起動しないため、更新日時もここで進める
    jst = timezone(timedelta(hours=9))
    now = datetime.now(jst).strftime("%Y-%m-%d %H:%M")
    text = re.sub(r"<!-- last_update -->.*?<!-- /last_update -->",
                  f"<!-- last_update -->{now}<!-- /last_update -->", text)
    return text, notes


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
    updated, notes = merge(readme, repos, tags, titles, metadata)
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
