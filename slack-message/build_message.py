import html
import json
import os
import regex
import requests
import sys

GITHUB_ACTOR = os.environ.get("GITHUB_ACTOR", "")
GITHUB_ACTOR_URL = f"https://github.com/{GITHUB_ACTOR}"
GITHUB_ASSETS_URL = os.environ.get("GITHUB_ASSETS_URL", "")
GITHUB_REPOSITORY = os.environ.get("GITHUB_REPOSITORY", "")
GITHUB_REPOSITORY_URL = f"https://github.com/{GITHUB_REPOSITORY}"
GITHUB_RUN_ATTEMPT = os.environ.get("GITHUB_RUN_ATTEMPT", "")
GITHUB_RUN_ID = os.environ.get("GITHUB_RUN_ID", "")
GITHUB_RUN_NUMBER = os.environ.get("GITHUB_RUN_NUMBER", "")
RELEASE_ICONS = {
    "failure": os.environ.get("RELEASE_FAILURE_ICON", "❌"),
    "pending": os.environ.get("RELEASE_PENDING_ICON", "⏳"),
    "success": os.environ.get("RELEASE_SUCCESS_ICON", "🚀"),
}
RELEASE_STATUS = os.environ.get("RELEASE_STATUS", "pending")
GITHUB_RUN_STATUS_ICON = RELEASE_ICONS.get(RELEASE_STATUS, RELEASE_ICONS["failure"])
GITHUB_RUN_URL = f"{GITHUB_REPOSITORY_URL}/actions/runs/{GITHUB_RUN_ID}/attempts/{GITHUB_RUN_ATTEMPT}"
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
GITHUB_USER_ATTACHMENTS_URL = "https://github.com/user-attachments"
MESSAGE_TEMPLATE = os.environ.get("MESSAGE_TEMPLATE", "")
PROJECT_NAME = os.environ.get("PROJECT_NAME", "")
PROJECT_TYPE = os.environ.get("PROJECT_TYPE", "website")
TARGET_NAME = os.environ.get("TARGET_NAME", "")
TARGET_URL = os.environ.get("TARGET_URL", "")
# "staging" or "production". Unset: staging when the target's name says so
# (staging.scorbit.io, heartbeat-staging, sws-staging.scorbit.io).
DEPLOY_ENVIRONMENT = os.environ.get("DEPLOY_ENVIRONMENT", "").lower() or (
    "staging" if "staging" in TARGET_NAME.lower() else "production"
)
IS_STAGING = DEPLOY_ENVIRONMENT == "staging"

github = requests.Session()
github.headers = {
    "Accept": "application/json",
    "Authorization": f"Bearer {GITHUB_TOKEN}",
}

image_html_re = regex.compile(r'<img.*?alt="(.*?)".*?src="(.*?)".*?>')
image_md_re = regex.compile(r"!\[(.*?)\]\((.*?)\)")
pull_re = regex.compile(rf"{regex.escape(GITHUB_REPOSITORY_URL)}/pull/([0-9]+)")
release_re = regex.compile(
    r"""
    ^\#+\s
    \[(?P<version>.*?)\]\((?P<compare_url>.*?)\)\s
    \((?P<date>.*?)\)$
    """,
    regex.VERBOSE,
)


def build_message():
    user = github.get(f"https://api.github.com/users/{GITHUB_ACTOR}").json()

    actor = user.get("name", GITHUB_ACTOR)
    actor_link = f"[{actor}]({GITHUB_ACTOR_URL})"
    icon = GITHUB_RUN_STATUS_ICON
    project = f"{PROJECT_NAME} {release['version']}".strip()
    project_link = f"[{project}]({release['compare_url']})"
    run_link = f"[{'run' if IS_STAGING else 'release'} {GITHUB_RUN_NUMBER}]({GITHUB_RUN_URL})"
    target = TARGET_NAME
    target_link = f"[{target}]({TARGET_URL})"
    verb = "released" if PROJECT_TYPE == "package" else "deployed"

    if MESSAGE_TEMPLATE == "images" and IS_STAGING:
        return  # staging posts one line, no screenshots

    if IS_STAGING:
        # One line per staging deploy (SB-7585): every merge triggers one.
        if RELEASE_STATUS == "success":
            icon = "🧪"  # 🚀 stays for production
        subject, commit_url = head_commit()
        what = f"[{subject}]({commit_url})" if subject else project_link
        plain = html.escape(subject, quote=False) or project
        summary = f"🧪 Staging, not production: {plain} to {target}"
        heading = f"{icon} *Staging, not production:* {what} {verb} to {target_link} by {actor_link} ({run_link})"
        notes = ""
    else:
        summary = f"🚀 Production: {actor} {verb} {project} to {target}"
        heading = f"{icon} *Production.* {actor_link} {verb} {project_link} to {target_link} via {run_link}"
        notes = release["notes"]

    if MESSAGE_TEMPLATE == "images":
        images = get_images(release)

        if not images:
            return

        return {
            "text": summary,
            "blocks": [
                {
                    "type": "image",
                    "title": {
                        "type": "plain_text",
                        "text": alt_text,
                    },
                    "image_url": image_url,
                    "alt_text": alt_text,
                }
                for alt_text, image_url in images
            ],
        }

    avatar_url = user.get("avatar_url", "")
    if avatar_url.startswith("https://private-avatars.githubusercontent.com"):
        avatar_url = f"https://avatars.githubusercontent.com/u/{user.get('id', '')}"

    return {
        "username": actor,
        "icon_url": avatar_url,
        "text": summary,
        "blocks": [
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": truncate_message(
                        transform_markdown(f"{heading}\n{notes}".rstrip()),
                    ),
                },
            }
        ],
        "unfurl_links": False,
        "unfurl_media": False,
    }


def head_commit():
    """The pushed commit's subject and URL; ("", "") outside a push event."""
    try:
        with open(os.environ.get("GITHUB_EVENT_PATH", "")) as f:
            commit = json.load(f).get("head_commit") or {}
    except (OSError, ValueError):
        return "", ""
    subject = (commit.get("message") or "").split("\n", 1)[0].strip()
    # Brackets would break the link syntax; transform_markdown escapes the rest.
    subject = subject.replace("[", "(").replace("]", ")")
    return subject, commit.get("url", "")


def find_images(text):
    return image_html_re.findall(text) + image_md_re.findall(text)


def get_images(release):
    images = []

    response = github.get(
        f"https://api.github.com/repos/{GITHUB_REPOSITORY}/pulls",
        params=dict(
            per_page=100,
            state="closed",
        ),
    )

    pulls = {pull["number"]: pull for pull in response.json()}

    for pull in release["pulls"]:
        pull = pulls.get(pull)

        if not pull:
            continue

        for text, url in find_images(pull["body"] or ""):
            # Skip badges and SVGs. Slack image blocks cannot render SVG, so
            # including one (e.g. CI-bot promo images injected into PR bodies)
            # makes Slack reject the whole message with invalid_blocks.
            if "badge" in url or url.lower().split("?")[0].endswith(".svg"):
                continue

            if url.startswith(GITHUB_USER_ATTACHMENTS_URL):
                if not GITHUB_ASSETS_URL:
                    continue
                url = url.replace(GITHUB_USER_ATTACHMENTS_URL, GITHUB_ASSETS_URL)

            images.append(
                (f"{pull['title']} #{pull['number']}: {text}".strip(": "), url)
            )

    return images


def get_release():
    heading = None
    notes = []

    with open("CHANGELOG.md", "r") as f:
        lines = f.readlines()
        heading = lines[4]
        for line in lines[6:]:
            if line.strip():
                notes.append(line.strip())
                continue
            break

    release = release_re.match(heading).groupdict()

    pulls = [int(pr) for pr in pull_re.findall("".join(notes))]

    notes = "\n".join(notes)

    return dict(**release, notes=notes, pulls=pulls)


def transform_markdown(text):
    """Transform markdown into Slack mrkdwn"""
    text = text.replace("\r\n", "\n")
    # preserve **markdown bold**
    text = text.replace("**", "\\*\\*")
    # convert images and links into slack links
    text = regex.sub(
        r"!?(\[((?:[^\[\]]+|(?1))+)\])(\(((?:[^\(\)]+|(?3))+)\))",
        lambda m: r"<{}|{}>".format(
            m.group(4),
            html.escape(regex.sub(r"\\([\[\]])", r"\1", m.group(2)), quote=False),
        ),
        text,
    )
    # convert lists into bullets
    text = regex.sub(
        r"(?<=^) *[·•●\-\*➤]+\s*(.*)",
        r" *•*  \1",
        text,
        flags=regex.MULTILINE,
    )
    # convert headings into bold
    text = regex.sub(
        r"(?<=^)\n*[#=_]+ *(.*?) *[#=_]* *\n*$",
        r"\n*\1*\n",
        text,
        flags=regex.MULTILINE,
    )
    # convert indentation into code blocks
    text = regex.sub(r"((?:\n {4}.*)+)", r"\n```\1\n```", text)
    text = regex.sub(r"^ {4}", r"", text, flags=regex.MULTILINE)
    # restore **markdown bold** as *slack bold*
    text = text.replace("\\*\\*", "*")
    # single space after periods otherwise sentences can wrap weird
    text = regex.sub(r"\. {2,}", ". ", text)
    return text


def truncate_message(message, max_length=3000):
    message_lines = message.split("\n")
    extra_lines = []

    heading_anchor = f"{release['version']}-{release['date']}".replace(".", "")
    changelog_url = f"{GITHUB_REPOSITORY_URL}/blob/HEAD/CHANGELOG.md#{heading_anchor}"
    more_line = ""

    while len("\n".join(message_lines)) > max_length - len(more_line):
        extra_lines.append(message_lines.pop())
        more_line = transform_markdown(f"+ [{len(extra_lines)} more]({changelog_url})")

    if more_line:
        message_lines.append(more_line)

    return "\n".join(message_lines)


if __name__ == "__main__":
    release = get_release()
    message = build_message()

    if message:
        print(json.dumps(message))
