"""Smart Condens: heating analysis per room, gas, boiler and valve offsets."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store

from .const import CONF_DASHBOARD, DOMAIN, STORAGE_VERSION
from .dashboard import async_remove_dashboard, async_setup_dashboard
from .manager import Manager, SmartCondensConfigEntry
from .offsets import async_restore_stored

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SWITCH,
    Platform.BUTTON,
]


async def async_setup_entry(
    hass: HomeAssistant, entry: SmartCondensConfigEntry
) -> bool:
    manager = Manager(hass, entry)
    await manager.async_load()
    entry.runtime_data = manager
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    manager.async_start()
    entry.async_on_unload(entry.add_update_listener(_async_reload))

    async def _started(_hass: HomeAssistant) -> None:
        manager.async_track_demand()
        manager.async_sample()
        manager.async_notify()
        await manager.offsets.async_step(tick=False)
        await manager.async_update_gas()

    entry.async_on_unload(async_at_started(hass, _started))

    if manager.cfg.get(CONF_DASHBOARD, True):
        await async_setup_dashboard(hass, entry)
    return True


async def _async_reload(hass: HomeAssistant, entry: SmartCondensConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(
    hass: HomeAssistant, entry: SmartCondensConfigEntry
) -> bool:
    if entry.disabled_by is not None:
        await entry.runtime_data.offsets.async_release()
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        entry.runtime_data.boiler.async_shutdown()
        entry.runtime_data.safestop.async_shutdown()
        entry.runtime_data.sniffer.async_shutdown()
        entry.runtime_data.poller.async_shutdown()
        entry.runtime_data.demand.async_shutdown()
        await entry.runtime_data.async_save()
        async_remove_dashboard(hass, entry)
    return unloaded


async def async_remove_entry(
    hass: HomeAssistant, entry: SmartCondensConfigEntry
) -> None:
    store: Store[dict] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
    data = await store.async_load() or {}
    await async_restore_stored(hass, data.get("offsets", {}))
    await store.async_remove()
