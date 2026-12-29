"""Party Permanent QR plugin for Music Assistant.

One permanent NFC/QR target:
  * LAN permanent link: MA LAN address + permanent join code, guest-only song
    requests on the party plaza page, reachable only on the home LAN.

The join code is long-lived (default 100 years, unlimited uses) and
auto-renewed, so the link never expires.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from music_assistant_models.config_entries import ConfigActionResult, ConfigEntry, ProviderConfig
from music_assistant_models.enums import ConfigEntryType
from music_assistant.helpers import guest_access
from music_assistant.models.plugin import PluginProvider

if TYPE_CHECKING:
    from music_assistant_models.provider import ProviderManifest
    from music_assistant.mass import MusicAssistant
    from music_assistant.models import ProviderInstanceType

# ---------------------------------------------------------------- constants
DOMAIN = "party_permanent"

CONF_BASE_URL = "base_url"                    # LAN address
CONF_LIFETIME_DAYS = "lifetime_days"
CONF_AUTO_RENEW = "auto_renew"
CONF_RENEW_INTERVAL_HOURS = "renew_interval_hours"

PARTY_GUEST_USER = "party_guest"
PARTY_GUEST_DISPLAY_NAME = "Party Guest"

DEFAULT_BASE_URL = "http://192.168.1.100:8095"
DEFAULT_LIFETIME_DAYS = 36500  # 100 years
DEFAULT_RENEW_INTERVAL_HOURS = 24
RENEW_WHEN_BELOW_DAYS = 3650  # renew when less than ~10 years remain

STICKERS_FILENAME = "stickers.json"
STATUS_FILENAME = "status.json"

# output file names
OWNER_QR_FILENAME = "owner_qr.png"
OWNER_LINK_FILENAME = "owner_link.txt"
# compatibility aliases (previous single-QR version)
LEGACY_QR_FILENAME = "permanent_qr.png"
LEGACY_LINK_FILENAME = "permanent_link.txt"

# plaza web page (served from MA frontend assets dir via /assets/<name>)
PLAZA_HTML_FILENAME = "party_plaza.html"
PLAZA_PATH = "/assets/" + PLAZA_HTML_FILENAME
# one-click copy helper page for the LAN permanent link in the config UI
COPY_HTML_FILENAME = "party_copy.html"
COPY_PATH = "/assets/" + COPY_HTML_FILENAME


def _utc() -> datetime:
    return datetime.now(timezone.utc)


def _sticker_dir(mass: MusicAssistant) -> str:
    """Directory inside MA config where we persist sticker notes and QR output."""
    path = os.path.join(mass.storage_path, DOMAIN)
    os.makedirs(path, exist_ok=True)
    return path


def _read_status(mass: MusicAssistant) -> dict[str, Any]:
    try:
        path = os.path.join(_sticker_dir(mass), STATUS_FILENAME)
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _qr_data_uri(mass: MusicAssistant, filename: str) -> str | None:
    try:
        path = os.path.join(_sticker_dir(mass), filename)
        with open(path, "rb") as handle:
            encoded = base64.b64encode(handle.read()).decode("ascii")
        return f"data:image/png;base64,{encoded}"
    except Exception:
        return None


def _sync_plaza_page(mass: MusicAssistant) -> None:
    """Copy the plaza + copy-helper HTML into MA's frontend assets dir."""
    try:
        from music_assistant.controllers.webserver.controller import locate_frontend

        assets_dir = os.path.join(locate_frontend(), "assets")
        os.makedirs(assets_dir, exist_ok=True)
        src_dir = os.path.dirname(os.path.abspath(__file__))
        for filename in (PLAZA_HTML_FILENAME, COPY_HTML_FILENAME):
            src = os.path.join(src_dir, filename)
            dst = os.path.join(assets_dir, filename)
            if os.path.isfile(src):
                with open(src, "rb") as f_in, open(dst, "wb") as f_out:
                    f_out.write(f_in.read())
                mass.logger.info("Frontend page synced to %s", dst)
            else:
                mass.logger.warning("Frontend HTML source not found: %s", src)
    except Exception as exc:  # pragma: no cover - defensive
        mass.logger.warning("Could not sync frontend pages: %s", exc)


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> ProviderInstanceType:
    """Initialize provider(instance) with given configuration."""
    return PartyPermanentPlugin(mass, manifest, config, set())


class PartyPermanentPlugin(PluginProvider):
    """Permanent LAN join link / QR provider."""

    def __init__(
        self,
        mass: MusicAssistant,
        manifest: ProviderManifest,
        config: ProviderConfig,
        supported_features: set,
    ) -> None:
        super().__init__(mass, manifest, config, supported_features)
        self._renew_task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self._unregister_handles: list = []

    # ------------------------------------------------------------ config ui
    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return Config entries to configure this provider."""
        status = _read_status(self.mass)
        code = status.get("code")
        link_url = self._owner_card_url(str(code)) if code else self._owner_base_url()
        link_qr = _qr_data_uri(self.mass, OWNER_QR_FILENAME)

        entries: list[ConfigEntry] = []

        # ---- 局域网永久链接 ----
        entries.append(
            ConfigEntry(
                key="owner_section",
                type=ConfigEntryType.LABEL,
                label="【局域网永久链接】连家里 WiFi 后碰 NFC / 扫码进入点歌广场（永久码，无时限）",
                description=(
                    "唯一入口：手机连家里局域网 WiFi，碰此 NFC 贴纸或扫此二维码进入局域网点歌广场，"
                    "携带永久码、可长期使用、无时限。客人离开局域网即无法访问，安全边界由局域网保证。"
                ),
            )
        )
        entries.append(
            ConfigEntry(
                key=CONF_BASE_URL,
                type=ConfigEntryType.STRING,
                default_value=DEFAULT_BASE_URL,
                required=True,
                label="局域网地址（MA 根地址，不带 /?join=）",
                description="例如 http://192.168.1.100:8095。手机需与 MA 在同一局域网。",
            )
        )
        entries.append(
            ConfigEntry(
                key="owner_url_label",
                type=ConfigEntryType.LABEL,
                label=f"局域网永久链接：{link_url}",
                description="复制这一行写进 NFC 贴纸 / 生成二维码，或点下方按钮一键复制。",
            )
        )
        entries.append(
            ConfigEntry(
                key="copy_owner_url_action",
                type=ConfigEntryType.ACTION,
                action="copy_owner_url",
                label="📋 复制局域网永久链接",
                action_label="📋 复制局域网永久链接",
                required=False,
            )
        )
        if link_qr:
            entries.append(
                ConfigEntry(
                    key="owner_qr_image",
                    type=ConfigEntryType.IMAGE,
                    label="局域网永久链接二维码（仅局域网可用）",
                    default_value=link_qr,
                    required=False,
                )
            )

        entries.append(
            ConfigEntry(
                key="usage_guide",
                type=ConfigEntryType.LABEL,
                label=(
                    "写卡：NFC Tools → 写入 → 添加记录 → URL/URI → 粘贴“局域网永久链接” → 贴近贴纸。"
                    "iPhone 无法碰 NFC 连 WiFi / 自动配网，可把同一链接做成二维码供扫码；"
                    "改地址后重启 MA 才会重新生成二维码。"
                ),
            )
        )
        entries.extend([
            ConfigEntry(
                key=CONF_LIFETIME_DAYS,
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_LIFETIME_DAYS,
                range=(1, 36500),
                required=True,
                label="永久码有效期（天）",
                description="默认 36500 天（约 100 年）。到期前自动续期，实际不会过期。",
            ),
            ConfigEntry(
                key=CONF_AUTO_RENEW,
                type=ConfigEntryType.BOOLEAN,
                default_value=True,
                required=False,
                label="自动续期",
                description="后台定期检查，快到期或被撤销时自动重签，二维码内容保持不变。",
            ),
            ConfigEntry(
                key=CONF_RENEW_INTERVAL_HOURS,
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_RENEW_INTERVAL_HOURS,
                range=(1, 720),
                required=False,
                depends_on=CONF_AUTO_RENEW,
                label="续期检查间隔（小时）",
                description="默认 24 小时检查一次。",
            ),
        ])
        return tuple(entries)

    async def handle_config_action(self, action: str) -> ConfigActionResult | None:
        """Open the copy helper page so the browser copies the LAN permanent link."""
        if action != "copy_owner_url":
            return await super().handle_config_action(action)

        code = _read_status(self.mass).get("code")
        link = self._owner_card_url(str(code)) if code else self._owner_base_url()
        copy_url = (
            f"{self._owner_base_url()}{COPY_PATH}"
            f"?kind=owner&url={quote(link, safe='')}"
        )
        return ConfigActionResult(
            open_url=copy_url,
            message="已打开局域网永久链接复制页，将自动复制到剪贴板",
        )

    # --------------------------------------------------------------- hooks
    async def handle_async_init(self) -> None:
        """Called by MA after config resolve: sync plaza page, issue code, start renew."""
        _sync_plaza_page(self.mass)
        await self.ensure_permanent_code(force=False)
        if bool(self.config.get_value(CONF_AUTO_RENEW, True)):
            self._renew_task = asyncio.create_task(self._renew_loop())
            self.logger.info("Permanent party code auto-renew task started")

    async def unload(self, is_removed: bool = False) -> None:
        """Cancel background task on unload. Do NOT revoke the code."""
        if self._renew_task is not None:
            self._renew_task.cancel()
            self._renew_task = None
        for unregister in self._unregister_handles:
            unregister()
        self._unregister_handles.clear()
        self.logger.info("Party Permanent QR unloaded (join code left intact)")

    # ------------------------------------------------------------- helpers
    def _owner_base_url(self) -> str:
        value = str(self.config.get_value(CONF_BASE_URL, DEFAULT_BASE_URL) or DEFAULT_BASE_URL)
        return value.rstrip("/")

    def _lifetime_hours(self) -> int:
        days = int(self.config.get_value(CONF_LIFETIME_DAYS, DEFAULT_LIFETIME_DAYS))
        return max(1, days) * 24

    async def _get_guest_user(self):
        return await guest_access.get_or_create_guest_user(
            self.mass, PARTY_GUEST_USER, PARTY_GUEST_DISPLAY_NAME
        )

    async def _active_code_info(self, user) -> dict[str, Any] | None:
        """Return code/expires_at/use_count for the newest active join code."""
        try:
            cursor = await self.mass.webserver.auth.database.execute(
                "SELECT code, created_at, expires_at, max_uses, use_count, device_name "
                "FROM join_codes WHERE user_id = :uid "
                "ORDER BY created_at DESC LIMIT 1",
                {"uid": user.user_id},
            )
            row = await cursor.fetchone()
            if row is None:
                return None
            info = dict(row)
            expires_at = datetime.fromisoformat(str(info["expires_at"]))
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            info["expires_dt"] = expires_at
            if expires_at <= _utc():
                return None
            max_uses = int(info.get("max_uses") or 0)
            if max_uses and int(info.get("use_count") or 0) >= max_uses:
                return None
            return info
        except Exception as exc:  # pragma: no cover - defensive
            self.logger.warning("Could not read join codes: %s", exc)
            return None

    def _owner_card_url(self, code: str) -> str:
        """LAN permanent link: plaza with the permanent code (LAN-only reachability)."""
        return f"{self._owner_base_url()}{PLAZA_PATH}?join={code}"

    @staticmethod
    def _write_text(path: str, text: str) -> None:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)

    def _write_outputs(self, code: str, expires_at: datetime) -> None:
        """Write LAN permanent link text, QR PNG and status JSON."""
        out_dir = _sticker_dir(self.mass)
        link_url = self._owner_card_url(code)

        # link text files
        self._write_text(os.path.join(out_dir, OWNER_LINK_FILENAME), link_url + "\n")
        # legacy aliases keep pointing at the LAN permanent link for old readers
        self._write_text(os.path.join(out_dir, LEGACY_LINK_FILENAME), link_url + "\n")

        status = {
            "code": code,
            "owner_url": link_url,
            "url": link_url,  # legacy field
            "expires_at": expires_at.isoformat(),
            "updated_at": _utc().isoformat(),
            "max_uses": 0,
            "permanent": True,
        }
        with open(os.path.join(out_dir, STATUS_FILENAME), "w", encoding="utf-8") as handle:
            json.dump(status, handle, ensure_ascii=False, indent=2)

        # QR images
        try:
            import segno

            for filename in (OWNER_QR_FILENAME, LEGACY_QR_FILENAME):
                qr = segno.make(link_url, error="m")
                qr.save(os.path.join(out_dir, filename), scale=8, border=4)
            self.logger.info("LAN permanent link QR written to %s", out_dir)
        except Exception as exc:  # pragma: no cover - defensive
            self.logger.warning("QR generation failed (segno missing?): %s", exc)

    # ----------------------------------------------------------- main logic
    async def ensure_permanent_code(self, force: bool = False) -> str | None:
        """Ensure a long-lived, unlimited-use join code exists; return LAN permanent link."""
        async with self._lock:
            guest_user = await self._get_guest_user()
            info = await self._active_code_info(guest_user)

            needs_new = force or info is None
            if info is not None:
                remaining = (info["expires_dt"] - _utc()).days
                if remaining < RENEW_WHEN_BELOW_DAYS:
                    needs_new = True

            if not needs_new and info is not None:
                code = str(info["code"])
                self.logger.debug("Reusing permanent party code (expires %s)", info["expires_at"])
            else:
                if info is not None:
                    await self.mass.webserver.auth.revoke_join_codes(guest_user)
                code, expires_at = await self.mass.webserver.auth.generate_join_code(
                    user=guest_user,
                    expires_in_hours=self._lifetime_hours(),
                    max_uses=0,
                    device_name="Party Guest (permanent)",
                )
                self.logger.info(
                    "Issued permanent party code %s, expires %s",
                    code,
                    expires_at.isoformat(),
                )
                info = {"expires_dt": expires_at}

            self._write_outputs(code, info["expires_dt"])
            return self._owner_card_url(code)

    async def _renew_loop(self) -> None:
        hours = int(self.config.get_value(CONF_RENEW_INTERVAL_HOURS, DEFAULT_RENEW_INTERVAL_HOURS))
        interval = max(1, hours) * 3600
        while True:
            try:
                await asyncio.sleep(interval)
                await self.ensure_permanent_code(force=False)
            except asyncio.CancelledError:
                break
            except Exception as exc:  # pragma: no cover - defensive
                self.logger.warning("Renew loop error: %s", exc)

    # -------------------------------------------------------------- api commands
    async def get_permanent_url(self) -> str:
        """Return the LAN permanent link (used by dashboards/scripts)."""
        url = await self.ensure_permanent_code(force=False)
        assert url is not None
        return url

    async def get_owner_url(self) -> str:
        """Return the LAN permanent link."""
        return self._owner_base_url()

    def get_sticker_dir(self) -> str:
        """Return the absolute path of the sticker/QR output directory."""
        return _sticker_dir(self.mass)

    # ---------------------------------------------------------- sticker notes
    def _sticker_path(self) -> str:
        return os.path.join(_sticker_dir(self.mass), STICKERS_FILENAME)

    def _read_stickers(self) -> list[dict[str, Any]]:
        path = self._sticker_path()
        if not os.path.isfile(path):
            return []
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _write_stickers(self, stickers: list[dict[str, Any]]) -> None:
        with open(self._sticker_path(), "w", encoding="utf-8") as handle:
            json.dump(stickers, handle, ensure_ascii=False, indent=2)

    async def list_stickers(self) -> list[dict[str, Any]]:
        return self._read_stickers()

    async def add_sticker(
        self, name: str, location: str = "", note: str = ""
    ) -> list[dict[str, Any]]:
        stickers = self._read_stickers()
        stickers.append(
            {
                "id": f"{int(_utc().timestamp())}",
                "name": name,
                "location": location,
                "note": note,
                "written_at": _utc().date().isoformat(),
            }
        )
        self._write_stickers(stickers)
        return stickers

    async def update_sticker(
        self, sticker_id: str, **changes: Any
    ) -> list[dict[str, Any]]:
        stickers = self._read_stickers()
        for item in stickers:
            if str(item.get("id")) == str(sticker_id):
                item.update(
                    {k: v for k, v in changes.items() if k in {"name", "location", "note"}}
                )
                break
        self._write_stickers(stickers)
        return stickers

    async def remove_sticker(self, sticker_id: str) -> list[dict[str, Any]]:
        stickers = [s for s in self._read_stickers() if str(s.get("id")) != str(sticker_id)]
        self._write_stickers(stickers)
        return stickers
