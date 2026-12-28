"""Texten i Home Assistants uppdateringsruta: vad ändras i uppdateringen?

Gör om resultatet från `BlueprintStore.async_diff` till Markdown. Namn och
värden kommer från blueprintens författare, så de skyddas innan de skrivs ut.
"""

from __future__ import annotations

import re
from typing import Any

from homeassistant.core import HomeAssistant

TEXTS: dict[str, dict[str, str]] = {
    "en": {
        "summary": "The blueprint has changed. Open the update to see what is new.",
        "up_to_date": "You have the latest version.",
        "failed": "Could not check what has changed. Open the blueprint in Blueprint Store or read the forum thread instead.",
        "identical": "The content is the same as what you have.",
        "ha_too_old": "The new version needs Home Assistant {need} or later, and you have {have}. Update Home Assistant first, otherwise the blueprint may stop working.",
        "breaking": "Everything that uses the blueprint stops working until you open it and fill in the new settings.",
        "nothing_to_adjust": "The update changes nothing you need to adjust.",
        "heading": "What changes in the update",
        "added_required": "New required settings",
        "now_required": "Settings that are now required",
        "changed_type": "Settings of a different type",
        "changed_default": "New default values",
        "removed": "Removed settings",
        "added_optional": "New optional settings",
        "default_help": "New default values only affect automations where you have not chosen a value yourself.",
        "used_by": "Used by",
        "not_used": "Not used by any automation or script yet.",
        "show_diff": "Show every change",
        "truncated": "The list is cut short.",
        "empty": "empty",
        "more": "and {n} more",
        "disclaimer": "Blueprint Store compared your file with the new one. The author's own notes, if there are any, are in the forum thread.",
    },
    "sv": {
        "summary": "Blueprinten har ändrats. Öppna uppdateringen för att se vad som är nytt.",
        "up_to_date": "Du har den senaste versionen.",
        "failed": "Det gick inte att kolla vad som har ändrats. Öppna blueprinten i Blueprint Store eller läs forumtråden i stället.",
        "identical": "Innehållet är detsamma som det du har.",
        "ha_too_old": "Den nya versionen kräver Home Assistant {need} eller senare, och du har {have}. Uppdatera Home Assistant först, annars kan blueprinten sluta fungera.",
        "breaking": "Allt som använder blueprinten slutar fungera tills du öppnar det och fyller i de nya inställningarna.",
        "nothing_to_adjust": "Uppdateringen ändrar inget som du behöver justera.",
        "heading": "Det här ändras i uppdateringen",
        "added_required": "Nya obligatoriska inställningar",
        "now_required": "Inställningar som nu är obligatoriska",
        "changed_type": "Inställningar som bytt typ",
        "changed_default": "Nya standardvärden",
        "removed": "Borttagna inställningar",
        "added_optional": "Nya valfria inställningar",
        "default_help": "Nya standardvärden påverkar bara automationer där du inte har valt ett eget värde.",
        "used_by": "Används av",
        "not_used": "Används inte av någon automation eller något skript än.",
        "show_diff": "Visa alla ändringar",
        "truncated": "Listan är avkortad.",
        "empty": "tomt",
        "more": "och {n} till",
        "disclaimer": "Blueprint Store har jämfört din fil med den nya. Om författaren har skrivit något själv står det i forumtråden.",
    },
}

# Så många inställningar räknas upp per rubrik innan resten bara blir en siffra.
MAX_NAMES = 15


def texts(hass: HomeAssistant) -> dict[str, str]:
    """Texterna på Home Assistants språk, med engelska som reserv."""
    return TEXTS.get((hass.config.language or "en").split("-")[0], TEXTS["en"])


def _escape(text: str) -> str:
    """Skydda text så att den varken tolkas som Markdown eller HTML."""
    text = " ".join(text.split()).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"([\\`*_{}\[\]()#+!|~:-])", r"\\\1", text)


def _user_link(hass: HomeAssistant, entity_id: str) -> str:
    """Namnet på en automation eller ett skript, länkat till redigeraren om det går."""
    state = hass.states.get(entity_id)
    name = _escape(state.name if state else entity_id)
    domain, object_id = entity_id.split(".", 1)
    automation_id = str(state.attributes.get("id") or "") if state else ""
    if domain == "automation" and re.fullmatch(r"[\w-]+", automation_id):
        return f"[{name}](/config/automation/edit/{automation_id})"
    if domain == "script":
        return f"[{name}](/config/script/edit/{object_id})"
    return name


def build(hass: HomeAssistant, changes: dict[str, Any]) -> str:
    """Skriv jämförelsen som Markdown, med det som kräver något av användaren först."""
    t = texts(hass)
    out: list[str] = []

    if changes["identical"]:
        return t["identical"]

    if changes["ha_too_old"]:
        text = t["ha_too_old"].format(
            need=changes["min_ha_version"], have=changes["ha_version"]
        )
        out.append(f'<ha-alert alert-type="error">{text}</ha-alert>')
    breaking = changes["added_required"] or changes["now_required"]
    if breaking and changes["used_by"]:
        out.append(f'<ha-alert alert-type="warning">{t["breaking"]}</ha-alert>')

    def value(text: str) -> str:
        return _escape(text) if text else t["empty"]

    def label(item: dict[str, Any]) -> str:
        name = _escape(item["name"])
        if item.get("old") is not None and item.get("new") is not None:
            return f"{name} ({value(item['old'])} → {value(item['new'])})"
        return name

    rows = []
    for key in (
        "added_required", "now_required", "changed_type",
        "changed_default", "removed", "added_optional",
    ):
        if items := changes[key]:
            names = ", ".join(label(i) for i in items[:MAX_NAMES])
            if len(items) > MAX_NAMES:
                names += " " + t["more"].format(n=len(items) - MAX_NAMES)
            rows.append(f"- **{t[key]}**: {names}")
    out.append(f"### {t['heading']}")
    out.append("\n".join(rows) if rows else t["nothing_to_adjust"])
    if changes["changed_default"]:
        out.append(t["default_help"])

    if changes["used_by"]:
        out.append(f"### {t['used_by']}")
        out.append("\n".join(f"- {_user_link(hass, e)}" for e in changes["used_by"]))
    else:
        out.append(t["not_used"])

    # Staketet måste vara längre än alla `-följder i koden, annars bryter koden sig ut.
    longest = max((len(m) for m in re.findall(r"`+", changes["diff"])), default=0)
    fence = "`" * max(3, longest + 1)
    end = f"\n\n{t['truncated']}" if changes["diff_truncated"] else ""
    out.append(
        f"<details><summary>{t['show_diff']}</summary>\n\n"
        f"{fence}diff\n{changes['diff']}\n{fence}{end}\n\n</details>"
    )
    out.append(t["disclaimer"])
    return "\n\n".join(out)
