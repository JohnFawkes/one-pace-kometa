#!/usr/bin/env python3
"""
Build / update a Kometa metadata file for One Pace using the data on
https://onepace.net/en/watch.

What it does
  * Scrapes every arc and episode ("part") from the One Pace watch page.
  * Updates episode titles, anime episodes, manga chapters and summaries.
  * Adds new episodes and seasons, and removes ones that no longer exist.
  * Leaves everything else in the file alone: show-level metadata, posters,
    backgrounds, sagas, comments and any extra keys you added by hand.

The watch page is a Next.js app. All of its data is embedded in the HTML as a
React Server Components ("flight") payload, so no browser or API key is
needed: one GET request returns everything.

Usage
  python build_metadata.py              # update the file in place
  python build_metadata.py --dry-run    # just print what would change
"""

from __future__ import annotations

# ============================================================================
# CONFIG - everything you might want to change lives here
# ============================================================================

# Kometa metadata file to update (relative to the repo root / working dir).
METADATA_FILE = "one-pace.yml"

# Page to scrape.
WATCH_URL = "https://onepace.net/en/watch"

# Key under `metadata:` that holds the show.
SHOW_KEY = "One Pace"

# --- Episodes ---------------------------------------------------------------
# Episode title format. Placeholders: {title} {anime_episodes} {manga_chapters} {part}
# The suffix is skipped automatically when it would just repeat the title
# (e.g. the "One Piece Fan Letter" special).
EPISODE_TITLE_FORMAT = "{title} ({anime_episodes})"

# Add "Covers anime episode(s): ..." / "Covers manga chapter(s): ..." lines
# under the description in every summary.
ADD_COVERS_TO_SUMMARY = True

# Keys deleted from every episode if found (left over from the hand-built file;
# the same info is already in the title and summary).
OBSOLETE_EPISODE_KEYS = ("anime_episodes", "manga_chapters")

# Text used when the site lists no anime episodes / manga chapters for a part.
EMPTY_VALUE = "N/A"

# Pin a title for a specific episode, keyed by the part's slug on the site.
# Example: {"romance-dawn-01": "The Dawn of Adventure"}
EPISODE_TITLE_OVERRIDES: dict[str, str] = {}

# Parts to leave out of the file, keyed by the part's slug on the site, with the
# longest running time (minutes) the part can have and still be skipped.
# A part is only skipped while the site lists it with no title and at most that
# long. If One Pace removes it, titles it or makes it a full episode, the season
# follows the site again and the run summary says so.
SKIP_PARTS: dict[str, int] = {
    "long-ring-long-land-00": 5,  # untitled 2-minute clip; Long Ring Long Land has 6 episodes without it
}

# --- Seasons ----------------------------------------------------------------
# Seasons are numbered in the order the arcs appear on the site (specials such
# as Gaimon get their own season, matching One Pace's own order). Arcs the site
# marks as standalone specials (Fan Letter, April Fools) go into season 0.
UPDATE_SEASON_TITLES = True
UPDATE_SEASON_SUMMARIES = True

# Appended to the season title while the site marks an arc as unfinished.
WIP_SUFFIX = " (WIP)"

# Rename seasons, keyed by the arc's slug on the site.
SEASON_TITLE_OVERRIDES: dict[str, str] = {
    "alabasta": "Arabasta",
    "if-you-could-go-anywhere-the-adventures-of-the-straw-hats": "The Adventures of the Straw Hats",
}

# Force an arc onto a specific season number, keyed by arc slug.
# Only needed if One Pace ever inserts an arc in the middle of the list and
# your Plex seasons don't follow.  Example: {"elbaph": 37}
SEASON_NUMBER_OVERRIDES: dict[str, int] = {}

SPECIALS_SEASON = 0
SPECIALS_TITLE = "Specials"
SPECIALS_SUMMARY = "One Pace Specials"

# Artwork added to brand-new seasons only ({season} = season number).
# Set to None to skip. When CHECK_NEW_SEASON_URLS is on, a URL is only added
# if it actually exists (HTTP 200), so new arcs don't point at missing images.
ASSETS_BASE_URL = "https://raw.githubusercontent.com/JohnFawkes/one-pace-kometa/main/assets"
NEW_SEASON_POSTER_URL = ASSETS_BASE_URL + "/posters/NeonVariant/seasons/{season}.png"
NEW_SEASON_BACKGROUND_URL = ASSETS_BASE_URL + "/backgrounds/default/seasons/{season}.png"
CHECK_NEW_SEASON_URLS = True

# Saga for brand-new seasons. None = copy the saga of the season before it.
NEW_SEASON_SAGA: str | None = None

# --- Add / remove behaviour -------------------------------------------------
REMOVE_MISSING_EPISODES = True
REMOVE_MISSING_SEASONS = True

# Season numbers the script should never touch.
SKIP_SEASONS: list[int] = []

# --- Safety -----------------------------------------------------------------
# Abort without writing if the site returns far fewer seasons/episodes than the
# file already has (protects against a site redesign wiping your file).
MIN_KEEP_RATIO = 0.8

# --- Networking / output ----------------------------------------------------
REQUEST_TIMEOUT = 60
USER_AGENT = "one-pace-kometa-metadata/1.0 (+https://github.com/)"
YAML_WIDTH = 4096  # stop long titles being wrapped onto two lines

# ============================================================================
# END CONFIG
# ============================================================================

import argparse
import io
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.scalarstring import LiteralScalarString
from urllib3.util.retry import Retry


class ScrapeError(RuntimeError):
    pass


# ----------------------------------------------------------------------------
# HTTP
# ----------------------------------------------------------------------------
def make_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=4,
        backoff_factor=2,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET", "HEAD"),
    )
    session.mount("https://", HTTPAdapter(max_retries=retry))
    session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en"})
    return session


def url_exists(session: requests.Session, url: str) -> bool:
    try:
        resp = session.head(url, allow_redirects=True, timeout=REQUEST_TIMEOUT)
        return resp.status_code == 200
    except requests.RequestException:
        return False


# ----------------------------------------------------------------------------
# Next.js flight payload parsing
# ----------------------------------------------------------------------------
PUSH_RE = re.compile(r"self\.__next_f\.push\((\[.*?\])\)\s*;?\s*</script>", re.S)
REF_RE = re.compile(r"^\$([0-9a-f]+)((?::[^:]+)*)$")


def extract_flight_payload(html: str) -> str:
    """Join every `self.__next_f.push([1, "..."])` chunk in the page."""
    chunks = []
    for match in PUSH_RE.finditer(html):
        try:
            arr = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        if len(arr) >= 2 and arr[0] == 1 and isinstance(arr[1], str):
            chunks.append(arr[1])
    if not chunks:
        raise ScrapeError("No Next.js flight data found in the page (site layout changed?)")
    return "".join(chunks)


def parse_flight_rows(payload: str) -> dict[str, Any]:
    """Split the flight payload into rows: `<hex id>:<json>\\n` or `<hex id>:T<hex len>,<text>`."""
    data = payload.encode("utf-8")
    rows: dict[str, Any] = {}
    i, n = 0, len(data)
    while i < n:
        colon = data.find(b":", i)
        if colon == -1:
            break
        row_id = data[i:colon].decode("ascii", "replace").strip()
        if data[colon + 1:colon + 2] == b"T":
            comma = data.find(b",", colon + 2)
            try:
                length = int(data[colon + 2:comma], 16)
            except ValueError:
                length = -1
            if comma != -1 and length >= 0:
                rows[row_id] = data[comma + 1:comma + 1 + length].decode("utf-8", "replace")
                i = comma + 1 + length
                continue
        end = data.find(b"\n", colon + 1)
        if end == -1:
            end = n
        raw = data[colon + 1:end].decode("utf-8", "replace")
        i = end + 1
        try:
            rows[row_id] = json.loads(raw)
        except json.JSONDecodeError:
            pass  # module imports (I[...]), hints, etc. - not data we need
    return rows


class Flight:
    """Resolves React flight references like "$undefined" or "$c:props:data:timeline:segments:3:chapters"."""

    def __init__(self, rows: dict[str, Any]):
        self.rows = rows

    def deref(self, value: Any, depth: int = 0) -> Any:
        if not isinstance(value, str) or not value.startswith("$"):
            return value
        if value == "$undefined":
            return None
        if value.startswith("$$"):
            return value[1:]
        match = REF_RE.match(value)
        if not match or depth > 25 or match.group(1) not in self.rows:
            return value
        node = self.rows[match.group(1)]
        for key in filter(None, match.group(2).split(":")):
            node = self._step(self.deref(node, depth + 1), key)
            if node is None:
                return None
        return self.deref(node, depth + 1)

    @staticmethod
    def _step(node: Any, key: str) -> Any:
        if isinstance(node, dict):
            return node.get(key)
        if isinstance(node, list):
            # React element: ["$", type, key, props]
            if key == "props" and len(node) >= 4 and node[0] == "$":
                return node[3]
            if key.isdigit() and int(key) < len(node):
                return node[int(key)]
        return None


# ----------------------------------------------------------------------------
# Site data model
# ----------------------------------------------------------------------------
@dataclass
class Part:
    slug: str
    number: Any
    title: str
    description: str
    chapters: str
    episodes: str
    minutes: int | None = None


@dataclass
class Arc:
    slug: str
    title: str
    description: str
    special: bool
    unfinished: bool
    chapters: str
    episodes: str
    parts: list[Part] = field(default_factory=list)


def clean_text(value: Any) -> str:
    if value is None:
        return ""
    return " ".join(str(value).split())


def parse_minutes(value: Any) -> int | None:
    """'2 min' -> 2, '1 hr' -> 60, '1 hr 5 min' -> 65; None if it can't be read."""
    text = clean_text(value).lower()
    hours = re.search(r"(\d+)\s*h", text)
    mins = re.search(r"(\d+)\s*m", text)
    if not hours and not mins:
        return None
    return (int(hours.group(1)) * 60 if hours else 0) + (int(mins.group(1)) if mins else 0)


def fmt_num(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value)


def format_terms(flight: Flight, value: Any) -> str:
    """{"terms": [{"from": 1, "to": 3}, {"from": 19, "to": 19}, {"text": "X"}]} -> "1 - 3, 19, X"."""
    value = flight.deref(value)
    if not isinstance(value, dict):
        return ""
    out = []
    for term in flight.deref(value.get("terms")) or []:
        term = flight.deref(term)
        if not isinstance(term, dict):
            continue
        text = flight.deref(term.get("text"))
        if text:
            out.append(clean_text(text))
            continue
        start, end = flight.deref(term.get("from")), flight.deref(term.get("to"))
        if start is None:
            continue
        if end is None or end == start:
            out.append(fmt_num(start))
        else:
            out.append(f"{fmt_num(start)} - {fmt_num(end)}")
    return ", ".join(out)


def find_arc_dicts(rows: dict[str, Any]) -> list[dict]:
    """Find every object that looks like an arc (has slug, title and a parts list), in page order."""
    found: list[dict] = []
    seen: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("slug"), str) and isinstance(node.get("parts"), list) and "title" in node:
                if node["slug"] not in seen:
                    seen.add(node["slug"])
                    found.append(node)
                return
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    for row in rows.values():
        walk(row)
    return found


def scrape_arcs(session: requests.Session, url: str) -> list[Arc]:
    resp = session.get(url, timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    rows = parse_flight_rows(extract_flight_payload(resp.text))
    flight = Flight(rows)

    arcs: list[Arc] = []
    for raw in find_arc_dicts(rows):
        get = lambda k, d=raw: flight.deref(d.get(k))  # noqa: E731
        arc = Arc(
            slug=get("slug"),
            title=clean_text(get("title")),
            description=clean_text(get("description")),
            special=bool(get("special")),
            unfinished=bool(get("unfinished")),
            chapters=format_terms(flight, raw.get("chapters")),
            episodes=format_terms(flight, raw.get("episodes")),
        )
        for raw_part in raw["parts"]:
            raw_part = flight.deref(raw_part)
            if not isinstance(raw_part, dict):
                continue
            pget = lambda k, d=raw_part: flight.deref(d.get(k))  # noqa: E731
            arc.parts.append(Part(
                slug=clean_text(pget("slug")),
                number=pget("part"),
                title=clean_text(pget("title")),
                description=clean_text(pget("description")),
                chapters=format_terms(flight, raw_part.get("chapters")),
                episodes=format_terms(flight, raw_part.get("episodes")),
                minutes=parse_minutes(pget("duration")),
            ))
        arcs.append(arc)

    if not arcs:
        raise ScrapeError("Found the page data but no arcs in it (site layout changed?)")
    return arcs


# ----------------------------------------------------------------------------
# Desired metadata (what the file *should* say)
# ----------------------------------------------------------------------------
@dataclass
class EpisodeData:
    title: str
    anime_episodes: str
    manga_chapters: str
    summary: str


@dataclass
class SeasonData:
    number: int
    title: str
    summary: str
    arc_slug: str | None
    episodes: dict[int, EpisodeData] = field(default_factory=dict)


def build_summary(description: str, anime: str, manga: str) -> str:
    lines = [description] if description else []
    if ADD_COVERS_TO_SUMMARY:
        lines.append(f"Covers anime episode(s): {anime}")
        lines.append(f"Covers manga chapter(s): {manga}")
    return "\n".join(lines)


def included_parts(arc: Arc, notes: list[str]) -> list[Part]:
    """The arc's parts minus any SKIP_PARTS entry that still matches (untitled and short)."""
    parts = []
    for part in arc.parts:
        if part.slug in SKIP_PARTS:
            length = f"{part.minutes} min" if part.minutes is not None else "unknown length"
            if not part.title and (part.minutes is None or part.minutes <= SKIP_PARTS[part.slug]):
                print(f"Skipping {part.slug} (untitled, {length})")
                continue
            notes.append(
                f"`{part.slug}` is no longer an untitled short clip on the site "
                f"(title: {part.title or 'none'}, {length}), so it's included again. "
                f"Remove it from SKIP_PARTS if that's intended."
            )
        parts.append(part)
    return parts


def build_episode(arc: Arc, part: Part, only_part: bool = False) -> EpisodeData:
    anime = part.episodes or EMPTY_VALUE
    manga = part.chapters or EMPTY_VALUE
    base = (
        EPISODE_TITLE_OVERRIDES.get(part.slug)
        or part.title
        or f"{arc.title} {fmt_num(part.number).zfill(2)}"  # e.g. "Long Ring Long Land 00"
    )
    if anime == EMPTY_VALUE or anime.lower() in base.lower():
        title = base
    else:
        title = EPISODE_TITLE_FORMAT.format(
            title=base, anime_episodes=anime, manga_chapters=manga, part=fmt_num(part.number)
        )
    # Single-episode arcs (specials) often only have a description at arc level.
    description = part.description or (arc.description if only_part else "")
    return EpisodeData(title, anime, manga, build_summary(description, anime, manga))


def build_desired(arcs: list[Arc], notes: list[str]) -> dict[int, SeasonData]:
    seasons: dict[int, SeasonData] = {}
    specials = SeasonData(SPECIALS_SEASON, SPECIALS_TITLE, SPECIALS_SUMMARY, None)
    position = 0

    site_slugs = {part.slug for arc in arcs for part in arc.parts}
    for slug in SKIP_PARTS:
        if slug not in site_slugs:
            notes.append(f"`{slug}` is no longer on the site; you can remove it from SKIP_PARTS.")

    for arc in arcs:
        parts = included_parts(arc, notes)
        if arc.special:
            for part in parts:
                specials.episodes[len(specials.episodes) + 1] = build_episode(arc, part, len(parts) == 1)
            continue

        position += 1
        number = SEASON_NUMBER_OVERRIDES.get(arc.slug, position)
        if number in seasons or number == SPECIALS_SEASON:
            raise ScrapeError(f"Season number {number} is used twice (arc '{arc.slug}'); check SEASON_NUMBER_OVERRIDES")

        title = SEASON_TITLE_OVERRIDES.get(arc.slug, arc.title)
        if arc.unfinished and WIP_SUFFIX:
            title += WIP_SUFFIX
        season = SeasonData(
            number=number,
            title=title,
            summary=build_summary(arc.description, arc.episodes or EMPTY_VALUE, arc.chapters or EMPTY_VALUE),
            arc_slug=arc.slug,
        )
        for index, part in enumerate(parts, start=1):
            season.episodes[index] = build_episode(arc, part, len(parts) == 1)
        seasons[number] = season

    if specials.episodes:
        seasons[SPECIALS_SEASON] = specials
    return dict(sorted(seasons.items()))


# ----------------------------------------------------------------------------
# Merge into the existing YAML
# ----------------------------------------------------------------------------
@dataclass
class Report:
    seasons_added: list[str] = field(default_factory=list)
    seasons_removed: list[str] = field(default_factory=list)
    seasons_changed: list[str] = field(default_factory=list)
    episodes_added: list[str] = field(default_factory=list)
    episodes_removed: list[str] = field(default_factory=list)
    episodes_changed: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # things to look at; not changes

    @property
    def has_changes(self) -> bool:
        return any((self.seasons_added, self.seasons_removed, self.seasons_changed,
                    self.episodes_added, self.episodes_removed, self.episodes_changed))

    def counts(self) -> str:
        bits = []
        for label, items in (
            ("seasons added", self.seasons_added),
            ("seasons removed", self.seasons_removed),
            ("seasons updated", self.seasons_changed),
            ("episodes added", self.episodes_added),
            ("episodes removed", self.episodes_removed),
            ("episodes updated", self.episodes_changed),
        ):
            if items:
                bits.append(f"{len(items)} {label}")
        return ", ".join(bits) or "no changes"

    def markdown(self) -> str:
        out = ["## One Pace metadata update", "", f"**{self.counts()}**", ""]
        for label, items in (
            ("Notes", self.notes),
            ("Seasons added", self.seasons_added),
            ("Seasons removed", self.seasons_removed),
            ("Seasons updated", self.seasons_changed),
            ("Episodes added", self.episodes_added),
            ("Episodes removed", self.episodes_removed),
            ("Episodes updated", self.episodes_changed),
        ):
            if items:
                out += [f"### {label}", *[f"- {i}" for i in items], ""]
        return "\n".join(out)


def set_field(target: CommentedMap, key: str, value: str, literal: bool = False) -> bool:
    """Set target[key] = value if it differs. Returns True when something changed."""
    old = target.get(key)
    if old is not None and str(old) == value:
        return False
    target[key] = LiteralScalarString(value) if literal else value
    return True


def sync_episodes(label: str, season_map: CommentedMap, want: SeasonData, report: Report) -> None:
    old_eps = season_map.get("episodes") or CommentedMap()
    new_eps = CommentedMap()

    for num in sorted(set(old_eps) | set(want.episodes)):
        tag = f"{label}E{num:02d}" if isinstance(num, int) else f"{label}E{num}"
        wanted = want.episodes.get(num)
        have = old_eps.get(num)

        if wanted is None:
            if REMOVE_MISSING_EPISODES:
                report.episodes_removed.append(f"{tag} {have.get('title', '') if isinstance(have, dict) else ''}".strip())
                continue
            new_eps[num] = have
            continue

        is_new = not isinstance(have, dict)
        if is_new:
            have = CommentedMap()

        changed = []
        if set_field(have, "title", wanted.title):
            changed.append("title")
        for key in OBSOLETE_EPISODE_KEYS:  # clean out keys from older versions of the file
            if have.pop(key, None) is not None:
                changed.append(f"removed {key}")
        if set_field(have, "summary", wanted.summary, literal=True):
            changed.append("summary")

        if is_new:
            report.episodes_added.append(f"{tag} {wanted.title}")
        elif changed:
            report.episodes_changed.append(f"{tag} {wanted.title} ({', '.join(changed)})")
        new_eps[num] = have

    season_map["episodes"] = new_eps


def new_season_map(session: requests.Session, num: int, want: SeasonData, built: CommentedMap) -> CommentedMap:
    season = CommentedMap()
    season["title"] = want.title
    for key, template in (("url_poster", NEW_SEASON_POSTER_URL), ("url_background", NEW_SEASON_BACKGROUND_URL)):
        if not template:
            continue
        url = template.format(season=num)
        if not CHECK_NEW_SEASON_URLS or url_exists(session, url):
            season[key] = url
        else:
            print(f"  note: {url} not found, leaving {key} off season {num}")
    if num != SPECIALS_SEASON:
        saga = NEW_SEASON_SAGA
        if saga is None:
            earlier = [s for n, s in built.items() if isinstance(n, int) and 0 < n < num and isinstance(s, dict)]
            saga = earlier[-1].get("saga") if earlier else None
        if saga:
            season["saga"] = saga
    season["summary"] = LiteralScalarString(want.summary)
    season["episodes"] = CommentedMap()
    return season


def merge(session: requests.Session, show: CommentedMap, desired: dict[int, SeasonData], report: Report) -> None:
    old_seasons = show.get("seasons") or CommentedMap()
    new_seasons = CommentedMap()

    for num in sorted(set(old_seasons) | set(desired), key=lambda n: (not isinstance(n, int), n if isinstance(n, int) else str(n))):
        label = f"S{num:02d}" if isinstance(num, int) else f"S{num}"
        have = old_seasons.get(num)
        want = desired.get(num)

        if num in SKIP_SEASONS:
            if have is not None:
                new_seasons[num] = have
            continue

        if want is None:
            if REMOVE_MISSING_SEASONS:
                title = have.get("title", "") if isinstance(have, dict) else ""
                report.seasons_removed.append(f"{label} {title}".strip())
                continue
            new_seasons[num] = have
            continue

        if not isinstance(have, dict):
            have = new_season_map(session, num, want, new_seasons)
            report.seasons_added.append(f"{label} {want.title}")
        elif want.arc_slug is not None:  # don't rewrite the hand-made Specials season text
            changed = []
            if UPDATE_SEASON_TITLES and set_field(have, "title", want.title):
                changed.append("title")
            if UPDATE_SEASON_SUMMARIES and set_field(have, "summary", want.summary, literal=True):
                changed.append("summary")
            if changed:
                report.seasons_changed.append(f"{label} {want.title} ({', '.join(changed)})")

        sync_episodes(label, have, want, report)
        new_seasons[num] = have

    show["seasons"] = new_seasons


def check_sanity(show: CommentedMap, desired: dict[int, SeasonData]) -> None:
    old_seasons = show.get("seasons") or {}
    old_season_count = len(old_seasons)
    old_ep_count = sum(len(s.get("episodes") or {}) for s in old_seasons.values() if isinstance(s, dict))
    new_season_count = len(desired)
    new_ep_count = sum(len(s.episodes) for s in desired.values())
    print(f"Site:  {new_season_count} seasons, {new_ep_count} episodes")
    print(f"File:  {old_season_count} seasons, {old_ep_count} episodes")
    if old_season_count and new_season_count < old_season_count * MIN_KEEP_RATIO:
        raise ScrapeError(f"Site returned only {new_season_count} seasons vs {old_season_count} in the file; refusing to write")
    if old_ep_count and new_ep_count < old_ep_count * MIN_KEEP_RATIO:
        raise ScrapeError(f"Site returned only {new_ep_count} episodes vs {old_ep_count} in the file; refusing to write")


# ----------------------------------------------------------------------------
# YAML I/O
# ----------------------------------------------------------------------------
def make_yaml() -> YAML:
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.width = YAML_WIDTH
    yaml.indent(mapping=2, sequence=4, offset=2)
    return yaml


def load_document(yaml: YAML, path: Path) -> tuple[CommentedMap, str]:
    if path.exists():
        with open(path, encoding="utf-8", newline="") as fh:  # read raw so CRLF files get rewritten as LF
            text = fh.read()
        doc = yaml.load(text) or CommentedMap()
    else:
        print(f"{path} not found, starting a new file")
        text, doc = "", CommentedMap()
    if not isinstance(doc.get("metadata"), dict):
        doc["metadata"] = CommentedMap()
    if not isinstance(doc["metadata"].get(SHOW_KEY), dict):
        show = CommentedMap()
        show["match"] = CommentedMap(title=SHOW_KEY)
        doc["metadata"][SHOW_KEY] = show
    return doc, text


def write_github_outputs(report: Report) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(report.markdown() + "\n")
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as fh:
            fh.write(f"changed={'true' if report.has_changes else 'false'}\n")
            fh.write(f"commit_message=Update One Pace metadata ({report.counts()})\n")


# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------
def main() -> int:
    parser = argparse.ArgumentParser(description="Update the One Pace Kometa metadata file from onepace.net")
    parser.add_argument("--file", default=METADATA_FILE, help=f"metadata file (default: {METADATA_FILE})")
    parser.add_argument("--url", default=WATCH_URL, help=f"watch page (default: {WATCH_URL})")
    parser.add_argument("--dry-run", action="store_true", help="show changes without writing the file")
    args = parser.parse_args()

    path = Path(args.file)
    session = make_session()
    yaml = make_yaml()

    report = Report()
    try:
        print(f"Fetching {args.url}")
        arcs = scrape_arcs(session, args.url)
        desired = build_desired(arcs, report.notes)
        doc, original_text = load_document(yaml, path)
        show = doc["metadata"][SHOW_KEY]
        check_sanity(show, desired)
    except (ScrapeError, requests.RequestException) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if os.environ.get("GITHUB_ACTIONS"):
        for note in report.notes:  # show up as warnings on the Actions run page
            print(f"::warning::{note}")
    merge(session, show, desired, report)

    buffer = io.StringIO()
    yaml.dump(doc, buffer)
    new_text = buffer.getvalue().replace("\r\n", "\n")  # always write LF line endings

    print()
    print(report.markdown())
    write_github_outputs(report)

    if new_text == original_text:
        print("File is already up to date.")
        return 0
    if args.dry_run:
        print(f"Dry run: {path} not written.")
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(new_text)
    print(f"Wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
