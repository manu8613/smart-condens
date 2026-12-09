"""Warns when the Tado Bridge (or any entity the user chooses) stops answering.

It does not touch the boiler: no eBUS message restarts it safely, and the bridge
being offline is not fixed by restarting the boiler.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from homeassistant.const import STATE_OFF, STATE_UNAVAILABLE, STATE_UNKNOWN

if TYPE_CHECKING:
    from .manager import Manager

BAD_STATES = {STATE_UNAVAILABLE, STATE_UNKNOWN, STATE_OFF, "disconnected"}
DOWN_SECONDS = 600  # ten minutes without answer before warning
NOTIFICATION = "smart_condens_bridge"


def is_down(state: str | None) -> bool:
    return state is None or state.lower() in BAD_STATES


class BridgeWatch:
    def __init__(self, manager: Manager) -> None:
        self.manager = manager
        self.down_since: float | None = None
        self.alerted = False
        self.status = "Sin vigilar"

    @property
    def entity_id(self) -> str | None:
        from . import const as c

        return self.manager.cfg.get(c.CONF_BRIDGE) or None

    async def async_check(self) -> None:
        """Called every five minutes and whenever the entity changes."""
        if not (entity_id := self.entity_id):
            self.status = "Sin vigilar"
            return
        state = self.manager.hass.states.get(entity_id)
        now = time.time()
        if is_down(state.state if state else None):
            self.down_since = self.down_since or now
            minutes = (now - self.down_since) / 60
            self.status = f"Sin comunicación desde hace {minutes:.0f} min"
            if not self.alerted and now - self.down_since >= DOWN_SECONDS:
                self.alerted = True
                await self._tell(
                    "El Bridge de Tado no responde desde hace "
                    f"{minutes:.0f} minutos ({entity_id}). Las válvulas y el "
                    "termostato no reciben cambios de Tado. Reinicia el Bridge "
                    "(desenchufar y enchufar). La caldera no se toca."
                )
            return
        self.down_since = None
        self.status = "Comunica con normalidad"
        if self.alerted:
            self.alerted = False
            await self._tell("El Bridge de Tado vuelve a comunicar.", dismiss=True)

    async def _tell(self, text: str, dismiss: bool = False) -> None:
        from homeassistant.components import persistent_notification

        hass = self.manager.hass
        if dismiss:
            persistent_notification.async_dismiss(hass, NOTIFICATION)
        else:
            persistent_notification.async_create(
                hass,
                text,
                title="Smart Condens: Bridge de Tado",
                notification_id=NOTIFICATION,
            )
        await self.manager.async_send(text)
