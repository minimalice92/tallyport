# SPDX-License-Identifier: Apache-2.0
"""Help → About (F36): version, connection provider, license, third-party notices,
source link and the not-affiliated line. The text is Markdown rendered with the same
converter as Help; the "About" section of the bundled user guide is appended when
present, so the box and the docs say the same thing."""

from __future__ import annotations

from pathlib import Path

from tallyport import branding
from tallyport.ui import helpdoc
from tallyport.ui.glossary import t, t_or
from tallyport.ui.platform import assets_dir

NOTICES_FILE = "THIRD-PARTY-NOTICES.txt"  # glossary: ok (file name)
ABOUT_SECTION = "About"  # glossary: ok (user-guide heading)


def about_markdown(
    identity: branding.Identity,
    versions: dict[str, str],
    provider: str,
    root: Path | None = None,
) -> str:
    lines = [
        f"# {identity.display_name}",
        "",
        t("about.version", version=versions.get("app", "?")),
        "",
        t("about.provider", provider=t_or(f"provider.{provider}", provider)),
        "",
        t("about.license", license=branding.LICENSE_ID),
        "",
        t("about.source", url=f"[{branding.SOURCE_URL}]({branding.SOURCE_URL})"),
        "",
        t("about.upstream"),
        "",
        f"*{branding.NOT_AFFILIATED}*",
    ]
    guide = helpdoc.user_guide(root)
    part = helpdoc.section(guide, ABOUT_SECTION) if guide else None
    if part:
        lines += ["", *part.splitlines()[1:]]  # without its heading
    details = [f"{k}: {v}" for k, v in sorted(versions.items()) if k != "app"]
    if details:
        lines += ["", t("about.details"), "", *(f"- `{d}`" for d in details)]
    return "\n".join(lines)


def about_html(
    identity: branding.Identity, versions: dict[str, str], provider: str, root: Path | None = None
) -> str:
    return helpdoc.to_html(about_markdown(identity, versions, provider, root))


def notices_text(root: Path | None = None) -> str:
    try:
        return ((root or assets_dir()) / NOTICES_FILE).read_text(encoding="utf-8")
    except OSError:
        return t("about.notices_missing")
