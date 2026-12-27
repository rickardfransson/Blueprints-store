"""Kärnan: hämtar katalogen, håller koll på vad som är installerat och installerar.

Installationen går genom Home Assistants egen blueprint-import
(samma kod som knappen "Importera blueprint" använder), så GitHub-, gist-
och forumlänkar hanteras exakt som i kärnan.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import difflib
import json
import logging
from pathlib import Path
from typing import Any

from awesomeversion import AwesomeVersion, AwesomeVersionException

from homeassistant.components.blueprint import importer, models
from homeassistant.components.blueprint.const import BLUEPRINT_FOLDER
from homeassistant.components.blueprint.errors import BlueprintInUse, FileAlreadyExists
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util, yaml as yaml_util

from .const import (
    BLUEPRINT_DOMAINS,
    CONF_INDEX_URL,
    DEFAULT_INDEX_URL,
    DOMAIN,
    STORAGE_KEY,
    STORAGE_VERSION,
    SUPPORTED_SCHEMA_VERSION,
    UPDATE_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)


class StoreError(HomeAssistantError):
    """Fel som visas för användaren i butikssidan.

    `code` översätts av sidan (se ERRORS i blueprint-store-panel.js),
    `detail` är den tekniska förklaringen och visas på engelska.
    """

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class IndexCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Hämtar index.json med jämna mellanrum."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass, _LOGGER, name=DOMAIN, update_interval=UPDATE_INTERVAL, config_entry=entry
        )
        self.url: str = entry.options.get(
            CONF_INDEX_URL, entry.data.get(CONF_INDEX_URL, DEFAULT_INDEX_URL)
        )

    async def _async_update_data(self) -> dict[str, Any]:
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(self.url, timeout=30) as resp:
                resp.raise_for_status()
                data = await resp.json(content_type=None)
        except Exception as err:  # noqa: BLE001
            raise UpdateFailed(f"Could not download the catalog from {self.url}: {err}") from err

        if not isinstance(data, dict) or not isinstance(data.get("blueprints"), list):
            raise UpdateFailed("The catalog has an unexpected format")
        if data.get("schema_version") != SUPPORTED_SCHEMA_VERSION:
            raise UpdateFailed(
                f"Catalog version {data.get('schema_version')} is not supported, please update the integration"
            )
        data["by_url"] = {bp["source_url"]: bp for bp in data["blueprints"] if bp.get("source_url")}
        return data


@dataclass
class Installed:
    """En blueprint som finns på disk."""

    domain: str
    path: str  # relativt blueprints/<domain>/
    source_url: str | None


def _scan_blueprint_folder(root: Path) -> list[Installed]:
    """Läs alla blueprints på disk och plocka ut deras source_url (körs i executor)."""
    found: list[Installed] = []
    for domain in BLUEPRINT_DOMAINS:
        base = root / domain
        if not base.is_dir():
            continue
        for file in base.rglob("*.yaml"):
            try:
                data = yaml_util.parse_yaml(file.read_text(encoding="utf-8"))
                meta = data.get("blueprint", {}) if isinstance(data, dict) else {}
                src = meta.get("source_url") if isinstance(meta, dict) else None
            except Exception:  # noqa: BLE001 - trasiga filer hoppas över
                continue
            found.append(Installed(domain, file.relative_to(base).as_posix(), src))
    return found


# Längsta diff som skickas till sidan. Större ändringar visas avkortade.
MAX_DIFF_LINES = 600


def used_by(hass: HomeAssistant, domain: str, path: str) -> list[str]:
    """Entiteterna (automationer, skript, mallar) som använder en blueprint.

    `path` är relativt blueprints/<domain>/, precis som i Home Assistant.
    Funktionerna finns i respektive integration; saknas integrationen eller
    funktionen (äldre versioner) räknas blueprinten som oanvänd.
    """
    try:
        if domain == "automation":
            from homeassistant.components.automation import automations_with_blueprint

            return sorted(automations_with_blueprint(hass, path))
        if domain == "script":
            from homeassistant.components.script import scripts_with_blueprint

            return sorted(scripts_with_blueprint(hass, path))
        if domain == "template":
            from homeassistant.components.template.helpers import templates_with_blueprint

            return sorted(templates_with_blueprint(hass, path))
    except (ImportError, KeyError, AttributeError):
        pass
    except Exception:  # noqa: BLE001 - användningen är bara information
        _LOGGER.debug("Kunde inte se vad som använder %s/%s", domain, path, exc_info=True)
    return []


def _flat_inputs(inputs: Any) -> dict[str, dict[str, Any]]:
    """Platta ut inputs, även de som ligger i sektioner."""
    flat: dict[str, dict[str, Any]] = {}
    for key, spec in (inputs or {}).items() if isinstance(inputs, dict) else []:
        if isinstance(spec, dict) and isinstance(spec.get("input"), dict):
            flat.update(_flat_inputs(spec["input"]))
        else:
            flat[str(key)] = spec if isinstance(spec, dict) else {}
    return flat


def _meta_of(text: str) -> dict[str, Any]:
    try:
        data = yaml_util.parse_yaml(text)
    except Exception:  # noqa: BLE001
        return {}
    meta = data.get("blueprint") if isinstance(data, dict) else None
    return meta if isinstance(meta, dict) else {}


def _selector_type(spec: dict[str, Any]) -> str | None:
    """Typen av inställning, t.ex. "number" eller "entity"."""
    selector = spec.get("selector")
    if isinstance(selector, dict) and selector:
        return str(next(iter(selector)))
    return selector if isinstance(selector, str) else None


# Längre standardvärden än så här (t.ex. hela åtgärdslistor) skrivs inte ut.
MAX_VALUE_LENGTH = 40


def _short_value(value: Any) -> str | None:
    """Ett standardvärde som kort text. "" betyder tomt, None att det är för långt."""
    if value is None or value in ("", [], {}):
        return ""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= MAX_VALUE_LENGTH else None


def ha_too_old(min_version: str | None) -> bool:
    """Kräver blueprinten ett nyare Home Assistant än det som körs?"""
    if not min_version:
        return False
    try:
        return AwesomeVersion(HA_VERSION) < AwesomeVersion(min_version)
    except AwesomeVersionException:
        return False


def compare_blueprints(old_text: str, new_text: str) -> dict[str, Any]:
    """Vad skiljer den installerade versionen från den nya?

    Det viktiga är nya obligatoriska inställningar: de saknas i automationer
    som redan använder blueprinten, och då slutar de fungera.
    """
    new_meta = _meta_of(new_text)
    old, new = _flat_inputs(_meta_of(old_text).get("input")), _flat_inputs(new_meta.get("input"))
    requires = new_meta.get("homeassistant")
    min_version = requires.get("min_version") if isinstance(requires, dict) else None

    def item(key: str, spec: dict[str, Any], **extra: Any) -> dict[str, Any]:
        return {"key": key, "name": str(spec.get("name") or key), **extra}

    added_required, added_optional, now_required = [], [], []
    changed_type, changed_default = [], []
    for key, spec in new.items():
        required = "default" not in spec
        if key not in old:
            (added_required if required else added_optional).append(item(key, spec))
            continue
        before = old[key]
        old_type, new_type = _selector_type(before), _selector_type(spec)
        if old_type and new_type and old_type != new_type:
            changed_type.append(item(key, spec, old=old_type, new=new_type))
        if "default" not in before:
            continue
        if required:
            now_required.append(item(key, spec))
        elif before["default"] != spec["default"]:
            changed_default.append(item(
                key, spec, old=_short_value(before["default"]), new=_short_value(spec["default"]),
            ))
    removed = [item(key, spec) for key, spec in old.items() if key not in new]

    diff = list(difflib.unified_diff(
        old_text.splitlines(), new_text.splitlines(),
        fromfile="installed", tofile="new", n=2, lineterm="",
    ))
    truncated = len(diff) > MAX_DIFF_LINES
    return {
        "added_required": added_required,
        "now_required": now_required,
        "added_optional": added_optional,
        "changed_type": changed_type,
        "changed_default": changed_default,
        "removed": removed,
        "min_ha_version": str(min_version) if min_version else None,
        "ha_version": HA_VERSION,
        "ha_too_old": ha_too_old(str(min_version) if min_version else None),
        "diff": "\n".join(diff[:MAX_DIFF_LINES]),
        "diff_truncated": truncated,
        "identical": not diff,
    }


class BlueprintStore:
    """Allt integrationen vet, samlat på ett ställe."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.coordinator = IndexCoordinator(hass, entry)
        # source_url -> {"sha256", "domain", "path", "installed_at"}
        # = blueprints som installerats via butiken (behövs för uppdateringar).
        self.tracked: dict[str, dict[str, Any]] = {}
        self._storage: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._on_tracked_change: list[Callable[[], None]] = []

    async def async_load(self) -> None:
        stored = await self._storage.async_load() or {}
        self.tracked = stored.get("tracked", {})

    @callback
    def async_listen_tracked(self, cb: Callable[[], None]) -> Callable[[], None]:
        self._on_tracked_change.append(cb)
        return lambda: self._on_tracked_change.remove(cb)

    # ------------------------------------------------------------------ katalog

    @property
    def index(self) -> dict[str, Any]:
        return self.coordinator.data or {"blueprints": [], "by_url": {}}

    def entry_for(self, source_url: str) -> dict[str, Any]:
        bp = self.index["by_url"].get(source_url)
        if bp is None:
            raise StoreError("not_in_catalog")
        return bp

    def update_available(self, source_url: str) -> bool:
        rec = self.tracked.get(source_url)
        bp = self.index["by_url"].get(source_url)
        return bool(rec and bp and rec.get("sha256") and rec["sha256"] != bp.get("sha256"))

    async def async_installed(self) -> dict[str, Installed]:
        root = Path(self.hass.config.path(BLUEPRINT_FOLDER))
        items = await self.hass.async_add_executor_job(_scan_blueprint_folder, root)
        return {i.source_url: i for i in items if i.source_url}

    # ------------------------------------------------------------ installation

    async def async_preview(self, source_url: str) -> dict[str, Any]:
        """Hämta blueprinten så att användaren kan läsa YAML:en innan installation."""
        self.entry_for(source_url)
        imported = await self._fetch(source_url)
        return {
            "yaml": imported.raw_data,
            "suggested_filename": imported.suggested_filename,
            "domain": imported.blueprint.domain,
        }

    async def async_diff(self, source_url: str) -> dict[str, Any]:
        """Jämför den installerade blueprinten med versionen i katalogen."""
        self.entry_for(source_url)
        inst = (await self.async_installed()).get(source_url)
        if inst is None:
            raise StoreError("not_installed")
        path = Path(self.hass.config.path(BLUEPRINT_FOLDER, inst.domain, inst.path))
        old_text = await self.hass.async_add_executor_job(path.read_text, "utf-8")
        imported = await self._fetch(source_url)
        blueprint = imported.blueprint
        blueprint.update_metadata(source_url=source_url)
        # Samma formatering som när filen sparas, så att bara riktiga ändringar syns.
        result = compare_blueprints(old_text, blueprint.yaml())
        result["used_by"] = used_by(self.hass, inst.domain, inst.path)
        return result

    async def async_remove(self, source_url: str) -> dict[str, Any]:
        """Ta bort en installerad blueprint, men bara om inget använder den."""
        inst = (await self.async_installed()).get(source_url)
        if inst is None:
            raise StoreError("not_installed")
        if users := used_by(self.hass, inst.domain, inst.path):
            raise StoreError("in_use", ", ".join(users))

        domain_blueprints = self.hass.data.get("blueprint", {})
        core = domain_blueprints.get(inst.domain) if isinstance(domain_blueprints, dict) else None
        if core is not None and hasattr(core, "async_remove_blueprint"):
            try:
                await core.async_remove_blueprint(inst.path)
            except BlueprintInUse as err:
                raise StoreError("in_use", str(err)) from err
        else:
            target = Path(self.hass.config.path(BLUEPRINT_FOLDER, inst.domain, inst.path))
            await self.hass.async_add_executor_job(target.unlink)

        if self.tracked.pop(source_url, None) is not None:
            await self._storage.async_save({"tracked": self.tracked})
            for cb in list(self._on_tracked_change):
                cb()
        return {"domain": inst.domain, "path": inst.path}

    async def async_install(self, source_url: str, overwrite: bool = False) -> dict[str, Any]:
        bp_entry = self.entry_for(source_url)
        imported = await self._fetch(source_url)
        blueprint = imported.blueprint
        blueprint.update_metadata(source_url=source_url)
        domain = blueprint.domain
        filename = imported.suggested_filename
        if not filename.endswith(".yaml"):
            filename = f"{filename}.yaml"

        installed = await self.async_installed()
        if (existing := installed.get(source_url)) is not None:
            filename, overwrite = existing.path, True  # uppdatera på samma ställe

        await self._save(domain, filename, blueprint, overwrite)

        self.tracked[source_url] = {
            "sha256": bp_entry.get("sha256"),
            "domain": domain,
            "path": filename,
            "installed_at": dt_util.utcnow().isoformat(),
        }
        await self._storage.async_save({"tracked": self.tracked})
        for cb in list(self._on_tracked_change):
            cb()
        return {"domain": domain, "path": filename}

    async def _fetch(self, source_url: str) -> importer.ImportedBlueprint:
        try:
            return await importer.fetch_blueprint_from_url(self.hass, source_url)
        except HomeAssistantError as err:
            raise StoreError("fetch_failed", str(err)) from err
        except Exception as err:  # noqa: BLE001
            raise StoreError("invalid_blueprint", str(err)) from err

    async def _save(
        self, domain: str, filename: str, blueprint: models.Blueprint, overwrite: bool
    ) -> None:
        """Spara via kärnans egen blueprint-hantering, med reservväg för äldre versioner."""
        domain_blueprints = self.hass.data.get("blueprint", {})
        core = domain_blueprints.get(domain) if isinstance(domain_blueprints, dict) else None
        if core is not None and hasattr(core, "async_add_blueprint"):
            try:
                await core.async_add_blueprint(blueprint, filename, allow_override=overwrite)
                return
            except FileAlreadyExists as err:
                raise StoreError("file_exists") from err
            except TypeError:
                _LOGGER.debug("Äldre Home Assistant, använder reservväg för att spara")

        target = Path(self.hass.config.path(BLUEPRINT_FOLDER, domain, filename))

        def _write() -> None:
            if target.exists() and not overwrite:
                raise StoreError("file_exists")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(blueprint.yaml(), encoding="utf-8")

        await self.hass.async_add_executor_job(_write)
        if self.hass.services.has_service(domain, "reload"):
            await self.hass.services.async_call(domain, "reload", blocking=True)
