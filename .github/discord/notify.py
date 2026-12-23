#!/usr/bin/env python3
"""Discord notifications for Mod Build Tools.

    python .github/discord/notify.py dev        post the current GitHub event to the dev channel
    python .github/discord/notify.py release    post the release announcement

    --dry-run          print the message instead of posting it
    --event NAME       (dev) event name, e.g. pull_request - defaults to GITHUB_EVENT_NAME
    --payload FILE     (dev) event payload - defaults to GITHUB_EVENT_PATH

Where to change what:

    a colour, an emoji, a limit       SETTINGS, right below
    the text or look of a message     its function under DEV FEED or RELEASE ANNOUNCEMENT
    which dev messages are posted     the triggers in .github/workflows/discord-dev.yml
    which workflows count as failed   the workflow_run list in discord-dev.yml

Only the standard library is used, so there is nothing to install.
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

# ═════════════════════════════════════════════════════════════════════════════
#  SETTINGS
# ═════════════════════════════════════════════════════════════════════════════

COLORS = {
    "info": 0x5865F2,
    "success": 0x43B581,
    "merged": 0x9B59B6,
    "failure": 0xED4245,
    "warning": 0xFAA61A,
    "neutral": 0x747F8D,
}

# Emojis of the announcement buttons (custom emojis of your Discord server).
EMOJI_CURSEFORGE = "<:curseforge:1221523392696684554>"
EMOJI_MODRINTH = "<:modrinth:1221523414766981180>"
EMOJI_GITHUB = "<:github:1187874357201088664>"
EMOJI_WIKI = "📖"

MAX_COMMITS = 10            # commits listed in one push message
PR_BODY_LIMIT = 1200        # characters of a pull request or review text
RELEASE_BODY_LIMIT = 1200   # characters of the release notes in the dev feed
CHANGELOG_LIMIT = 3400      # characters of the changelog in the announcement

# Repository variables (Settings → Secrets and variables → Actions → Variables)
# read by this script, all optional:
#   MOD_NAME               name in the announcement title, default: repository name
#   MOD_ICON_URL           thumbnail of the announcement
#   DISCORD_PING_ROLE_ID   role pinged by the announcement
#   CURSEFORGE_SLUG / CURSEFORGE_ID / CURSEFORGE_URL   CurseForge button
#   MODRINTH_SLUG / MODRINTH_ID / MODRINTH_URL         Modrinth button
#   WIKI_URL               Wiki button


# ═════════════════════════════════════════════════════════════════════════════
#  DEV FEED
#
#  One function per GitHub event. It gets the event payload and returns a
#  message (see message() below), or None to post nothing.
# ═════════════════════════════════════════════════════════════════════════════

def on_push(event):
    if from_bot(event):
        return None
    commits = [commit for commit in event.get("commits") or [] if commit.get("message")]
    if not commits:
        return None

    branch = str(event.get("ref") or "").removeprefix("refs/heads/")
    lines = []
    for commit in commits[:MAX_COMMITS]:
        author = commit.get("author") or {}
        who = author.get("username") or author.get("name")
        lines.append(f"[`{commit['id'][:7]}`]({commit.get('url')}) {first_line(commit['message'])}"
                     + (f" — {who}" if who else ""))
    if len(commits) > MAX_COMMITS:
        lines.append(f"… and {len(commits) - MAX_COMMITS} more")

    return message(embed(
        title=f"{plural(len(commits), 'new commit')} in {branch}",
        url=event.get("compare"),
        color="info",
        author=event.get("sender"),
        description="\n".join(lines),
    ))


def on_pull_request(event):
    if from_bot(event):
        return None
    pr = event.get("pull_request") or {}
    action = event.get("action")

    if pr.get("merged"):
        verb, color = "merged", "merged"
    elif action == "closed":
        verb, color = "closed", "failure"
    elif action in ("opened", "reopened"):
        verb, color = action, "success"
    elif action == "ready_for_review":
        verb, color = "ready for review", "success"
    else:
        return None

    footer = [repo(), f"{pr['head']['ref']} → {pr['base']['ref']}"]
    if pr.get("additions") is not None:
        footer.append(f"+{pr['additions']} / -{pr['deletions']}")
    labels = ", ".join(label["name"] for label in pr.get("labels") or [])
    if labels:
        footer.append(labels)

    return message(embed(
        title=f"Pull request #{pr['number']} {verb}: {pr['title']}",
        url=pr.get("html_url"),
        color=color,
        author=event.get("sender"),
        description=clean_body(pr.get("body"), PR_BODY_LIMIT),
        footer=" • ".join(footer),
    ))


def on_pull_request_review(event):
    if from_bot(event) or event.get("action") != "submitted":
        return None
    pr = event.get("pull_request") or {}
    review = event.get("review") or {}
    verb = {
        "approved": "approved",
        "changes_requested": "requested changes on",
    }.get(str(review.get("state")).lower(), "reviewed")
    body = clean_body(review.get("body"), PR_BODY_LIMIT)

    return message(embed(
        title=f"{review['user']['login']} {verb} #{pr['number']}: {pr['title']}",
        url=review.get("html_url"),
        color="info" if body else "neutral",
        author=review.get("user"),
        description=body,
    ))


def on_release(event):
    if event.get("action") != "published":
        return None
    release = event.get("release") or {}
    pre = release.get("prerelease")

    return message(embed(
        title=f"Release published: {release.get('name') or release['tag_name']}",
        url=release.get("html_url"),
        color="warning" if pre else "success",
        author=event.get("sender"),
        description=fit_lines(clean_body(release.get("body")), RELEASE_BODY_LIMIT),
        footer=f"{repo()} • {release['tag_name']}" + (" • pre-release" if pre else ""),
    ))


def on_workflow_run(event):
    run = event.get("workflow_run") or {}
    if event.get("action") != "completed" or run.get("conclusion") not in ("failure", "timed_out"):
        return None

    return message(
        embed(
            title=f"{run['name']} failed",
            url=run.get("html_url"),
            color="failure",
            description=(f"Branch `{run.get('head_branch')}` at `{str(run.get('head_sha'))[:7]}`, "
                         f"run #{run.get('run_number')} (attempt {run.get('run_attempt')}), "
                         f"triggered by `{run.get('event')}`."),
            footer=f"{repo()} • {run['conclusion']}",
        ),
        buttons=[("Open the run", "", run.get("html_url"))],
    )


def on_watch(event):
    if from_bot(event) or event.get("action") != "started":
        return None
    repository = event.get("repository") or {}

    return message(embed(
        title=f"{event['sender']['login']} starred {repository.get('name')}",
        url=repository.get("html_url"),
        color="warning",
        author=event.get("sender"),
        description=f"{repository.get('stargazers_count')} stars in total.",
    ))


def on_fork(event):
    if from_bot(event):
        return None
    fork = event.get("forkee") or {}

    return message(embed(
        title=f"New fork: {fork.get('full_name')}",
        url=fork.get("html_url"),
        color="neutral",
        author=event.get("sender"),
        description=f"{(event.get('repository') or {}).get('forks_count')} forks in total.",
    ))


DEV_MESSAGES = {
    "push": on_push,
    "pull_request": on_pull_request,
    "pull_request_target": on_pull_request,
    "pull_request_review": on_pull_request_review,
    "release": on_release,
    "workflow_run": on_workflow_run,
    "watch": on_watch,
    "fork": on_fork,
}


# ═════════════════════════════════════════════════════════════════════════════
#  RELEASE ANNOUNCEMENT
#
#  Its input is the releases.json that discord-release.yml collects with gh,
#  newest release first. See load_releases() for the fields of a release.
# ═════════════════════════════════════════════════════════════════════════════

def announcement(releases):
    newest = releases[0]
    versions = unique(sorted((r["mc"] for r in releases if r["mc"]), key=version_key))
    loaders = unique(loader for r in releases for loader in r["loaders"])

    title = mod_name()
    if newest["version"]:
        title += f" {newest['version']}"
    if versions:
        title += f" - Minecraft {', '.join(versions)}"
    if loaders:
        title += " [" + "/".join(loader.upper() for loader in loaders) + "]"

    changelog = fit_lines("\n".join(combine_changelogs(releases)).strip(), CHANGELOG_LIMIT)
    if len(releases) == 1:
        links = f"**[Full changelog on GitHub]({newest['url']})**"
    else:
        links = "**Full changelog:** " + " · ".join(f"[{r['label']}]({r['url']})" for r in releases)

    role = var("DISCORD_PING_ROLE_ID")
    ping = f"<@&{role}>" if role and env("MBT_PING").lower() != "false" else ""

    return message(
        embed(
            title=title,
            url=newest["url"],
            color="warning" if newest["prerelease"] else "success",
            description=(changelog or "_No changelog for this release._") + "\n\n" + links,
            thumbnail=var("MOD_ICON_URL"),
            footer=f"{repo()} • {', '.join(r['tag'] for r in releases)}",
        ),
        buttons=[
            ("CurseForge", EMOJI_CURSEFORGE, curseforge_url()),
            ("Modrinth", EMOJI_MODRINTH, modrinth_url()),
            ("GitHub", EMOJI_GITHUB, newest["url"]),
            ("Wiki", EMOJI_WIKI, var("WIKI_URL")),
        ],
        ping=ping,
    )


def announcement_warnings(releases) -> list:
    warnings = []
    blind = [r["tag"] for r in releases if not r["has_build_data"]]
    if blind:
        warnings.append(f"No build data for {', '.join(blind)} - version and Minecraft version are "
                        "taken from the tag, the loaders are unknown. The 'internal-<tag>' artifact "
                        "of the release build has expired or was never uploaded.")
    mod_versions = sorted({r["version"] for r in releases} - {""})
    if len(mod_versions) > 1:
        warnings.append(f"The releases carry different mod versions ({', '.join(mod_versions)}); "
                        "the title uses the newest one.")
    days = sorted({r["published_at"][:10] for r in releases if r["published_at"]})
    if len(days) > 1:
        warnings.append(f"These releases were published on different days ({days[0]} … {days[-1]}). "
                        "Did you mean to announce them together?")
    return warnings


def curseforge_url() -> str:
    if var("CURSEFORGE_URL"):
        return var("CURSEFORGE_URL")
    if var("CURSEFORGE_SLUG"):
        return f"https://www.curseforge.com/minecraft/mc-mods/{var('CURSEFORGE_SLUG')}"
    if var("CURSEFORGE_ID"):
        return f"https://www.curseforge.com/projects/{var('CURSEFORGE_ID')}"
    return ""


def modrinth_url() -> str:
    if var("MODRINTH_URL"):
        return var("MODRINTH_URL")
    project = var("MODRINTH_SLUG") or var("MODRINTH_ID")
    return f"https://modrinth.com/mod/{project}" if project else ""


def mod_name() -> str:
    return var("MOD_NAME") or repo().split("/")[-1]


# ═════════════════════════════════════════════════════════════════════════════
#  Everything below is plumbing - no need to touch it to change a message.
# ═════════════════════════════════════════════════════════════════════════════

# Discord's own limits; longer text is cut instead of failing.
LIMITS = {"content": 2000, "title": 256, "description": 4096, "footer": 2048,
          "field": 1024, "button": 80, "buttons": 25}


# ── building messages ────────────────────────────────────────────────────────

def embed(*, title, url=None, color="info", description="", author=None, footer=None, thumbnail=""):
    """One embed. author is a GitHub user object; footer defaults to the repository."""
    result = {"title": clip(tidy(title), LIMITS["title"]), "color": COLORS[color]}
    if url:
        result["url"] = url
    if description and description.strip():
        result["description"] = clip(description.strip(), LIMITS["description"])
    if author and author.get("login"):
        result["author"] = {"name": author["login"]}
        if author.get("html_url"):
            result["author"]["url"] = author["html_url"]
        if author.get("avatar_url"):
            result["author"]["icon_url"] = author["avatar_url"]
    result["footer"] = {"text": clip(tidy(footer or repo()), LIMITS["footer"])}
    if thumbnail and thumbnail.startswith("http"):
        result["thumbnail"] = {"url": thumbnail}
    return result


def message(embed, *, buttons=(), ping=""):
    """A webhook message: one embed, link buttons as (label, emoji, url) - a
    button without a url is left out - and an optional ping. Only the ping may
    mention anyone; text that came from GitHub never can."""
    payload = {
        "embeds": [embed],
        "allowed_mentions": {"parse": [], "roles": re.findall(r"<@&(\d+)>", ping), "users": []},
    }
    if ping:
        payload["content"] = clip(ping, LIMITS["content"])

    components = []
    for label, emoji, url in buttons:
        if not url or not str(url).startswith("http"):
            continue
        button = {"type": 2, "style": 5, "label": clip(label, LIMITS["button"]), "url": url}
        if emoji:
            custom = re.fullmatch(r"<(a?):(\w+):(\d+)>", emoji)
            button["emoji"] = ({"name": custom[2], "id": custom[3], "animated": bool(custom[1])}
                               if custom else {"name": emoji})
        components.append(button)
    components = components[:LIMITS["buttons"]]
    if components:
        payload["components"] = [{"type": 1, "components": components[i:i + 5]}
                                 for i in range(0, len(components), 5)]
    return payload


# ── posting ──────────────────────────────────────────────────────────────────

class ApiError(RuntimeError):
    def __init__(self, code: int, body: str):
        super().__init__(f"Discord answered HTTP {code}: {clip(body, 400)}")
        self.body = body or ""


def post(webhook: str, payload: dict) -> None:
    """Posts to a webhook. Should Discord refuse the link buttons, the same
    links are posted as a field of the embed instead."""
    try:
        send(webhook, payload)
    except ApiError as error:
        if "components" not in payload or "component" not in error.body.lower():
            raise
        warn("Discord refused the link buttons, posting plain links instead.")
        buttons = [b for row in payload.pop("components") for b in row["components"]]
        links = " • ".join(f"[{b['label']}]({b['url']})" for b in buttons)
        payload["embeds"][0].setdefault("fields", []).append(
            {"name": "Links", "value": clip(links, LIMITS["field"]), "inline": False})
        send(webhook, payload)


def send(webhook: str, payload: dict) -> None:
    # Webhooks not owned by an application need with_components for link buttons.
    url = webhook + ("&" if "?" in webhook else "?") + "wait=true"
    if "components" in payload:
        url += "&with_components=true"
    data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json",
               "User-Agent": "mod-build-tools-discord (+https://github.com/MisterJulsen/MC-Modding-Build-Tools)"}

    for attempt in range(5):
        request = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=30):
                return
        except urllib.error.HTTPError as error:
            body = error.read().decode("utf-8", errors="replace")
            if attempt == 4 or (error.code != 429 and error.code < 500):
                raise ApiError(error.code, body) from None
            delay = 2 ** attempt
            if error.code == 429:
                try:
                    delay = float(json.loads(body).get("retry_after", 5))
                except (ValueError, AttributeError):
                    delay = 5
            log(f"Discord answered {error.code}, retrying in {delay:.0f}s")
            time.sleep(min(delay + 0.5, 60))
        except urllib.error.URLError as error:
            if attempt == 4:
                raise ApiError(0, str(error.reason)) from None
            time.sleep(2 ** attempt)


# ── release data ─────────────────────────────────────────────────────────────

def load_releases() -> list:
    path = env("MBT_RELEASES") or "releases.json"
    data = read_json(path)
    if not data:
        fail(f"No release data in {path}. discord-release.yml writes it.")

    releases = []
    for entry in data if isinstance(data, list) else [data]:
        meta = entry.get("metadata") or {}
        tag = str(entry.get("tag") or "")

        # Without build data the tag still carries version and Minecraft
        # version: v3.1.0+mc1.20.1, or v3.1.0+mc1.20-1.20.1-C6 for several.
        mc = str(meta.get("minecraft_label") or meta.get("minecraft_version") or "")
        if not mc:
            found = re.search(r"[+-]mc([0-9]+(?:\.[0-9]+)*(?:-[0-9]+(?:\.[0-9]+)*)?)", tag)
            mc = found[1] if found else ""

        releases.append({
            "tag": tag,
            "version": str(meta.get("mod_version") or re.sub(r"^[vV]", "", tag.split("+", 1)[0])),
            "mc": mc,
            "label": mc or tag,
            "loaders": [loader_name(item) for item in meta.get("supported_loaders") or meta.get("loaders") or []],
            "url": str(entry.get("url") or ""),
            "body": str(entry.get("body") or ""),
            "published_at": str(entry.get("published_at") or ""),
            "prerelease": bool(entry.get("prerelease")),
            "has_build_data": bool(meta),
        })

    releases.sort(key=lambda r: r["published_at"], reverse=True)
    return releases


def loader_name(loader) -> str:
    names = {"forge": "Forge", "neoforge": "NeoForge", "fabric": "Fabric", "quilt": "Quilt"}
    return names.get(str(loader).lower(), str(loader).capitalize())


def combine_changelogs(releases: list) -> list:
    """Merges the changelogs of several releases line by line. A line all of
    them have stays as it is, any other line is tagged with the Minecraft
    versions that have it: "- [1.20.1] Fixed: …". The newest release sets the
    order, lines only the others have are appended."""
    sources = [(r["label"], clean_body(r["body"]).split("\n")) for r in releases]
    if len(sources) == 1:
        return sources[0][1]

    owners = {}
    for label, lines in sources:
        for line in lines:
            if tidy(line):
                owners.setdefault(tidy(line), [])
                if label not in owners[tidy(line)]:
                    owners[tidy(line)].append(label)

    merged, seen = [], set()
    for index, (_, lines) in enumerate(sources):
        for line in lines:
            key = tidy(line)
            if not key:
                if index == 0:
                    merged.append(line)
                continue
            if key in seen:
                continue
            seen.add(key)
            labels = owners[key]
            if len(labels) == len(sources):
                merged.append(line)
            else:
                # The tag goes behind the list marker, so indentation survives.
                head, rest = re.match(r"^(\s*(?:[-*+]\s+|\d+[.)]\s+)?)(.*)$", line, re.S).groups()
                merged.append(f"{head}[{', '.join(sorted(labels, key=version_key))}] {rest}")
    return merged


def version_key(text):
    """Sorts 1.9 before 1.20, which an alphabetical sort would not."""
    return [(1, int(part), "") if part.isdigit() else (0, 0, part)
            for part in re.split(r"(\d+)", str(text)) if part]


# ── small helpers ────────────────────────────────────────────────────────────

def env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


@functools.cache
def repository_variables() -> dict:
    """The repository variables, which the workflows hand over as GITHUB_VARS_JSON."""
    try:
        return json.loads(env("GITHUB_VARS_JSON") or "{}")
    except json.JSONDecodeError:
        warn("GITHUB_VARS_JSON is not valid JSON, ignoring the repository variables.")
        return {}


def var(name: str) -> str:
    return str(repository_variables().get(name) or "").strip()


def repo() -> str:
    return env("GITHUB_REPOSITORY")


def from_bot(event) -> bool:
    sender = event.get("sender") or {}
    return str(sender.get("login", "")).endswith("[bot]") or sender.get("type") == "Bot"


def first_line(text) -> str:
    return clip(tidy(str(text).split("\n")[0]), 100)


def plural(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")


def unique(items) -> list:
    return list(dict.fromkeys(items))


def tidy(text) -> str:
    """One line, no double spaces."""
    return re.sub(r"\s+", " ", str(text or "")).strip()


def clip(text, limit: int) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def clean_body(text, limit: int = 0) -> str:
    """A GitHub text without html comments and blank line runs."""
    text = re.sub(r"<!--.*?-->", "", str(text or "").replace("\r\n", "\n"), flags=re.S)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return clip(text, limit) if limit else text


def fit_lines(text: str, limit: int) -> str:
    """Cuts text to the limit at a line break, so no entry ends halfway."""
    if len(text) <= limit:
        return text
    kept = ""
    for line in text.split("\n"):
        if len(kept) + len(line) + 1 > limit - 2:
            break
        kept += line + "\n"
    return (kept.rstrip() + "\n…") if kept.strip() else clip(text, limit)


def read_json(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return None
    except json.JSONDecodeError as error:
        fail(f"{path} is not valid JSON: {error}")


def log(text: str) -> None:
    print(text, flush=True)


def warn(text: str) -> None:
    print(f"::warning::{text}", flush=True)


def fail(text: str) -> None:
    print(f"::error::{text}", file=sys.stderr, flush=True)
    sys.exit(1)


def write_summary(markdown: str) -> None:
    if env("GITHUB_STEP_SUMMARY"):
        with open(env("GITHUB_STEP_SUMMARY"), "a", encoding="utf-8") as handle:
            handle.write(markdown.rstrip() + "\n")


# ── commands ─────────────────────────────────────────────────────────────────

def deliver(payload: dict, webhook_name: str, dry_run: bool) -> None:
    if dry_run:
        log(json.dumps(payload, indent=2, ensure_ascii=False))
        log("Dry run, nothing was posted.")
        return
    webhook = env(webhook_name)
    if not webhook:
        log(f"{webhook_name} is not set, nothing to do.")
        return
    post(webhook, payload)
    log("Posted.")


def command_dev(args) -> None:
    name = args.event or env("GITHUB_EVENT_NAME")
    handler = DEV_MESSAGES.get(name)
    if not handler:
        log(f"No dev message for the event '{name}'.")
        return
    event = read_json(args.payload or env("GITHUB_EVENT_PATH")) or {}
    payload = handler(event)
    if payload is None:
        log(f"'{name}' ({event.get('action') or 'no action'}): nothing to post.")
        return
    deliver(payload, "DISCORD_DEV_WEBHOOK", args.dry_run)


def command_release(args) -> None:
    releases = load_releases()
    payload = announcement(releases)
    warnings = announcement_warnings(releases)
    for text in warnings:
        warn(text)

    summary = ["### Release announcement" + ("  _(dry run, nothing was posted)_" if args.dry_run else ""), ""]
    for text in warnings:
        summary += ["> [!WARNING]", f"> {text}", ""]
    summary += ["```json", json.dumps(payload, indent=2, ensure_ascii=False), "```"]
    write_summary("\n".join(summary))

    deliver(payload, "DISCORD_RELEASE_WEBHOOK", args.dry_run)


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        # A Windows console in cp1252 must not crash on an emoji.
        stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(prog="notify.py", description="Discord notifications for Mod Build Tools")
    commands = parser.add_subparsers(dest="command", required=True)

    dev = commands.add_parser("dev", help="post the current GitHub event to the dev channel")
    dev.add_argument("--event", default="")
    dev.add_argument("--payload", default="")
    dev.add_argument("--dry-run", action="store_true")
    dev.set_defaults(handler=command_dev)

    release = commands.add_parser("release", help="post the release announcement")
    release.add_argument("--dry-run", action="store_true")
    release.set_defaults(handler=command_release)

    args = parser.parse_args()
    args.dry_run = args.dry_run or env("MBT_DRY_RUN").lower() == "true"
    try:
        args.handler(args)
    except ApiError as error:
        fail(str(error))


if __name__ == "__main__":
    main()
