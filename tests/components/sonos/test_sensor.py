"""Tests for the Sonos battery sensor platform."""

from collections.abc import Callable, Coroutine
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock, PropertyMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator
from soco.exceptions import NotSupportedException

from homeassistant.components.sensor import SCAN_INTERVAL
from homeassistant.components.sonos import DOMAIN
from homeassistant.components.sonos.binary_sensor import ATTR_BATTERY_POWER_SOURCE
from homeassistant.components.sonos.const import (
    BATTERY_SCAN_INTERVAL,
    DISCOVERY_INTERVAL,
    UPNP_ST,
)
from homeassistant.components.sonos.sensor import (
    HA_POWER_SOURCE_BATTERY,
    HA_POWER_SOURCE_CHARGING_BASE,
    HA_POWER_SOURCE_USB,
    SensorDeviceClass,
)
from homeassistant.components.ssdp import SsdpChange
from homeassistant.config_entries import RELOAD_AFTER_UPDATE_DELAY
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    translation,
)
from homeassistant.helpers.service_info.ssdp import ATTR_UPNP_UDN, SsdpServiceInfo
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import MockSoCo, SoCoMockFactory, SonosMockEvent, SonosMockSubscribe


async def test_entity_registry_unsupported(
    hass: HomeAssistant, async_setup_sonos, soco, entity_registry: er.EntityRegistry
) -> None:
    """Test sonos device without battery registered in the device registry."""
    soco.get_battery_info.side_effect = NotSupportedException

    await async_setup_sonos()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert "media_player.zone_a_zone_a" in entity_registry.entities
    assert "sensor.zone_a_zone_a_battery" not in entity_registry.entities
    assert "binary_sensor.zone_a_zone_a_charging" not in entity_registry.entities


async def test_entity_registry_supported(
    hass: HomeAssistant, async_autosetup_sonos, soco, entity_registry: er.EntityRegistry
) -> None:
    """Test sonos device with battery registered in the device registry."""
    await hass.async_block_till_done(wait_background_tasks=True)

    assert "media_player.zone_a" in entity_registry.entities
    assert "sensor.zone_a_battery" in entity_registry.entities
    assert "binary_sensor.zone_a_charging" in entity_registry.entities
    assert "sensor.zone_a_power_source" in entity_registry.entities


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_battery_attributes(
    hass: HomeAssistant, async_autosetup_sonos, soco, entity_registry: er.EntityRegistry
) -> None:
    """Test sonos device with battery state."""
    battery = entity_registry.entities["sensor.zone_a_battery"]
    battery_state = hass.states.get(battery.entity_id)
    assert battery_state.state == "100"
    assert battery_state.attributes.get("unit_of_measurement") == "%"

    power = entity_registry.entities["binary_sensor.zone_a_charging"]
    power_state = hass.states.get(power.entity_id)
    assert power_state.state == STATE_ON
    assert (
        power_state.attributes.get(ATTR_BATTERY_POWER_SOURCE) == "SONOS_CHARGING_RING"
    )

    power_source = entity_registry.entities["sensor.zone_a_power_source"]
    power_source_state = hass.states.get(power_source.entity_id)
    assert power_source_state.state == HA_POWER_SOURCE_CHARGING_BASE
    assert power_source_state.attributes.get("device_class") == SensorDeviceClass.ENUM
    assert power_source_state.attributes.get("options") == [
        HA_POWER_SOURCE_BATTERY,
        HA_POWER_SOURCE_CHARGING_BASE,
        HA_POWER_SOURCE_USB,
    ]
    result = translation.async_translate_state(
        hass,
        power_source_state.state,
        Platform.SENSOR,
        DOMAIN,
        power_source.translation_key,
        None,
    )
    assert result == "Charging base"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_power_source_unknown_state(
    hass: HomeAssistant,
    async_setup_sonos: Callable[[], Coroutine[Any, Any, None]],
    soco: MockSoCo,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test bad value for power source."""
    soco.get_battery_info.return_value = {
        "Level": 100,
        "PowerSource": "BAD_POWER_SOURCE",
    }

    with caplog.at_level("WARNING"):
        await async_setup_sonos()
        assert "Unknown power source" in caplog.text
        assert "BAD_POWER_SOURCE" in caplog.text
        assert "Zone A" in caplog.text

    power_source = entity_registry.entities["sensor.zone_a_power_source"]
    power_source_state = hass.states.get(power_source.entity_id)
    assert power_source_state.state == STATE_UNKNOWN


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_power_source_none(
    hass: HomeAssistant,
    async_setup_sonos: Callable[[], Coroutine[Any, Any, None]],
    soco: MockSoCo,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test none value for power source."""
    soco.get_battery_info.return_value = {
        "Level": 100,
        "PowerSource": None,
    }

    await async_setup_sonos()

    power_source = entity_registry.entities["sensor.zone_a_power_source"]
    power_source_state = hass.states.get(power_source.entity_id)
    assert power_source_state.state == STATE_UNAVAILABLE


async def test_battery_on_s1(
    hass: HomeAssistant,
    async_setup_sonos,
    soco,
    device_properties_event,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test battery state updates on a Sonos S1 device."""
    soco.get_battery_info.return_value = {}

    await async_setup_sonos()
    await hass.async_block_till_done(wait_background_tasks=True)

    subscription = soco.deviceProperties.subscribe.return_value
    sub_callback = subscription.callback

    assert "sensor.zone_a_zone_a_battery" not in entity_registry.entities
    assert "binary_sensor.zone_a_zone_a_charging" not in entity_registry.entities

    # Update the speaker with a callback event
    sub_callback(device_properties_event)
    await hass.async_block_till_done(wait_background_tasks=True)

    battery = entity_registry.entities["sensor.zone_a_zone_a_battery"]
    battery_state = hass.states.get(battery.entity_id)
    assert battery_state.state == "100"

    power = entity_registry.entities["binary_sensor.zone_a_zone_a_charging"]
    power_state = hass.states.get(power.entity_id)
    assert power_state.state == STATE_OFF
    assert power_state.attributes.get(ATTR_BATTERY_POWER_SOURCE) == "BATTERY"


async def test_device_payload_without_battery(
    hass: HomeAssistant,
    async_setup_sonos,
    soco,
    device_properties_event,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test device properties event update without battery info."""
    soco.get_battery_info.return_value = None

    await async_setup_sonos()
    await hass.async_block_till_done(wait_background_tasks=True)

    subscription = soco.deviceProperties.subscribe.return_value
    sub_callback = subscription.callback

    bad_payload = "BadKey:BadValue"
    device_properties_event.variables["more_info"] = bad_payload

    sub_callback(device_properties_event)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert bad_payload in caplog.text


async def test_device_payload_without_battery_and_ignored_keys(
    hass: HomeAssistant,
    async_setup_sonos,
    soco,
    device_properties_event,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test device properties event update without battery info and ignored keys."""
    soco.get_battery_info.return_value = None

    await async_setup_sonos()
    await hass.async_block_till_done(wait_background_tasks=True)

    subscription = soco.deviceProperties.subscribe.return_value
    sub_callback = subscription.callback

    ignored_payload = "SPID:InCeiling,TargetRoomName:Bouncy House"
    device_properties_event.variables["more_info"] = ignored_payload

    sub_callback(device_properties_event)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert ignored_payload not in caplog.text


async def test_audio_input_sensor(
    hass: HomeAssistant,
    async_autosetup_sonos,
    soco,
    tv_event,
    no_media_event,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test audio input sensor."""
    subscription = soco.avTransport.subscribe.return_value
    sub_callback = subscription.callback
    sub_callback(tv_event)
    await hass.async_block_till_done(wait_background_tasks=True)

    audio_input_sensor = entity_registry.entities["sensor.zone_a_audio_input_format"]
    audio_input_state = hass.states.get(audio_input_sensor.entity_id)
    assert audio_input_state.state == "Dolby 5.1"

    # Set mocked input format to new value and ensure poll success
    no_input_mock = PropertyMock(return_value="No input")
    type(soco).soundbar_audio_input_format = no_input_mock

    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)

    no_input_mock.assert_called_once()
    audio_input_state = hass.states.get(audio_input_sensor.entity_id)
    assert audio_input_state.state == "No input"

    # Ensure state is not polled when source is not TV and state is already "No input"
    sub_callback(no_media_event)
    await hass.async_block_till_done(wait_background_tasks=True)

    unpolled_mock = PropertyMock(return_value="Will not be polled")
    type(soco).soundbar_audio_input_format = unpolled_mock

    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)

    unpolled_mock.assert_not_called()
    audio_input_state = hass.states.get(audio_input_sensor.entity_id)
    assert audio_input_state.state == "No input"


async def test_microphone_binary_sensor(
    hass: HomeAssistant,
    async_autosetup_sonos,
    soco,
    device_properties_event,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test microphone binary sensor."""
    assert "binary_sensor.zone_a_microphone" in entity_registry.entities

    mic_binary_sensor = entity_registry.entities["binary_sensor.zone_a_microphone"]
    mic_binary_sensor_state = hass.states.get(mic_binary_sensor.entity_id)
    assert mic_binary_sensor_state.state == STATE_OFF

    # Update the speaker with a callback event
    subscription = soco.deviceProperties.subscribe.return_value
    subscription.callback(device_properties_event)
    await hass.async_block_till_done(wait_background_tasks=True)

    mic_binary_sensor_state = hass.states.get(mic_binary_sensor.entity_id)
    assert mic_binary_sensor_state.state == STATE_ON


async def test_favorites_sensor(
    hass: HomeAssistant,
    async_autosetup_sonos,
    soco,
    fire_zgs_event,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test Sonos favorites sensor."""
    favorites = entity_registry.entities["sensor.sonos_favorites"]
    assert hass.states.get(favorites.entity_id) is None

    # Enable disabled sensor
    entity_registry.async_update_entity(entity_id=favorites.entity_id, disabled_by=None)
    await hass.async_block_till_done()

    # Fire event to cancel poll timer and avoid triggering errors during time jump
    service = soco.contentDirectory
    empty_event = SonosMockEvent(soco, service, {})
    subscription = service.subscribe.return_value
    subscription.callback(event=empty_event)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Reload the integration to enable the sensor
    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1),
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    # Trigger subscription callback for speaker discovery
    await fire_zgs_event()

    favorites_updated_event = SonosMockEvent(
        soco, service, {"favorites_update_id": "2", "container_update_i_ds": "FV:2,2"}
    )
    with patch(
        "homeassistant.components.sonos.favorites.SonosFavorites.update_cache",
        return_value=True,
    ):
        subscription.callback(event=favorites_updated_event)
        await hass.async_block_till_done(wait_background_tasks=True)


def _battery_entity_id(entity_registry: er.EntityRegistry, uid: str) -> str | None:
    return entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, f"{uid}-battery"
    )


def _discovery_info(soco: MockSoCo) -> SsdpServiceInfo:
    return SsdpServiceInfo(
        ssdp_location=f"http://{soco.ip_address}:1400/",
        ssdp_st=UPNP_ST,
        ssdp_usn=f"uuid:{soco.uid}::{UPNP_ST}",
        upnp={ATTR_UPNP_UDN: f"uuid:{soco.uid}"},
    )


async def test_hidden_speaker_battery(
    hass: HomeAssistant,
    async_setup_sonos: Callable[[], Coroutine[Any, Any, None]],
    config_entry: MockConfigEntry,
    soco: MockSoCo,
    hidden_soco: MockSoCo,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a hidden speaker only gets battery entities on its own device."""
    assert await async_setup_component(hass, "config", {})
    await async_setup_sonos()

    battery = _battery_entity_id(entity_registry, hidden_soco.uid)
    charging = entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, DOMAIN, f"{hidden_soco.uid}-power"
    )
    assert hass.states.get(battery).state == "100"
    assert hass.states.get(charging).state == STATE_ON

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, hidden_soco.uid), config_entry.entry_id
    )
    assert {
        entry.unique_id
        for entry in er.async_entries_for_device(
            entity_registry, device.id, include_disabled_entities=True
        )
    } == {
        f"{hidden_soco.uid}-battery",
        f"{hidden_soco.uid}-power",
        f"{hidden_soco.uid}-power_source",
    }

    client = await hass_ws_client(hass)
    response = await client.remove_device(device.id)
    assert not response["success"]

    # A flat speaker stops responding
    hidden_soco.get_battery_info.side_effect = ConnectionError
    freezer.tick(BATTERY_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(battery).state == STATE_UNAVAILABLE
    primary_battery = _battery_entity_id(entity_registry, soco.uid)
    assert hass.states.get(primary_battery).state == "100"

    hidden_soco.get_battery_info.side_effect = None
    hidden_soco.get_battery_info.return_value = {
        "Level": 50,
        "PowerSource": "BATTERY",
    }
    freezer.tick(BATTERY_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(battery).state == "50"
    assert hass.states.get(charging).state == STATE_OFF


@pytest.mark.parametrize(
    "battery_response",
    [
        pytest.param({"side_effect": NotSupportedException}, id="not_supported"),
        pytest.param({"return_value": {}}, id="empty"),
    ],
)
async def test_hidden_speaker_without_battery(
    hass: HomeAssistant,
    async_setup_sonos: Callable[[], Coroutine[Any, Any, None]],
    config_entry: MockConfigEntry,
    hidden_soco: MockSoCo,
    device_registry: dr.DeviceRegistry,
    battery_response: dict[str, Any],
) -> None:
    """Test a hidden speaker without a battery, like a sub, is not added."""
    hidden_soco.get_battery_info.configure_mock(**battery_response)

    await async_setup_sonos()

    assert not device_registry.async_get_device_by_identifier(
        (DOMAIN, hidden_soco.uid), config_entry.entry_id
    )


async def test_hidden_speaker_retried_on_discovery(
    hass: HomeAssistant,
    async_setup_sonos: Callable[[], Coroutine[Any, Any, None]],
    hidden_soco: MockSoCo,
    discover: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an unreachable hidden speaker is added when discovered later."""
    hidden_soco.get_battery_info.side_effect = ConnectionError
    await async_setup_sonos()
    assert _battery_entity_id(entity_registry, hidden_soco.uid) is None

    hidden_soco.get_battery_info.side_effect = None
    ssdp_callback = discover.call_args.args[1]
    ssdp_callback(_discovery_info(hidden_soco), SsdpChange.ALIVE)
    await hass.async_block_till_done(wait_background_tasks=True)

    battery = _battery_entity_id(entity_registry, hidden_soco.uid)
    assert hass.states.get(battery).state == "100"


async def test_hidden_speaker_retried_by_manual_hosts_poll(
    hass: HomeAssistant,
    soco: MockSoCo,
    hidden_soco: MockSoCo,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the manual hosts poll retries an unreachable hidden speaker."""
    hidden_soco.get_battery_info.side_effect = ConnectionError
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"media_player": {"hosts": [soco.ip_address]}}}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    # Run the subscription fallbacks now, as they would otherwise retry as well
    freezer.tick(1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    hidden_soco.get_battery_info.assert_called()
    assert _battery_entity_id(entity_registry, hidden_soco.uid) is None

    hidden_soco.get_battery_info.side_effect = None
    freezer.tick(DISCOVERY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    battery = _battery_entity_id(entity_registry, hidden_soco.uid)
    assert hass.states.get(battery).state == "100"


async def test_hidden_speaker_disabled(
    hass: HomeAssistant,
    async_setup_sonos: Callable[[], Coroutine[Any, Any, None]],
    config_entry: MockConfigEntry,
    soco: MockSoCo,
    hidden_soco: MockSoCo,
    fire_zgs_event: Callable[[], Coroutine[Any, Any, None]],
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a disabled hidden speaker is not polled."""
    await async_setup_sonos()
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, hidden_soco.uid), config_entry.entry_id
    )
    device_registry.async_update_device(
        device.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    hidden_soco.get_battery_info.reset_mock()

    freezer.tick(BATTERY_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    hidden_soco.get_battery_info.assert_not_called()

    # The mock subscription only waits for its first callback
    soco.zoneGroupTopology.subscribe.return_value = SonosMockSubscribe(soco.ip_address)
    soco.get_battery_info.reset_mock()
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    await fire_zgs_event()

    soco.get_battery_info.assert_called()
    hidden_soco.get_battery_info.assert_not_called()


async def test_hidden_speaker_becomes_visible(
    hass: HomeAssistant,
    async_setup_sonos: Callable[[], Coroutine[Any, Any, None]],
    soco_factory: SoCoMockFactory,
    soco: MockSoCo,
    hidden_soco: MockSoCo,
    discover: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an unpaired speaker is fully set up and takes over its battery entities."""
    await async_setup_sonos()
    hidden_soco.get_battery_info.return_value = {
        "Level": 40,
        "PowerSource": "BATTERY",
    }

    new_soco = soco_factory.cache_mock(MockSoCo(), "192.168.42.4", "Zone B")
    with patch.object(
        MockSoCo,
        "visible_zones",
        new_callable=PropertyMock,
        return_value={soco, hidden_soco, new_soco},
    ):
        ssdp_callback = discover.call_args.args[1]
        ssdp_callback(_discovery_info(new_soco), SsdpChange.ALIVE)
        service = new_soco.zoneGroupTopology
        sub_callback = (
            await service.subscribe.return_value.wait_for_callback_to_be_set()
        )
        sub_callback(SonosMockEvent(new_soco, service, {}))
        await hass.async_block_till_done(wait_background_tasks=True)

    assert entity_registry.async_get_entity_id(
        Platform.MEDIA_PLAYER, DOMAIN, hidden_soco.uid
    )
    battery = _battery_entity_id(entity_registry, hidden_soco.uid)
    assert hass.states.get(battery).state == "40"
    assert "does not generate unique IDs" not in caplog.text

    hidden_soco.get_battery_info.return_value = {
        "Level": 30,
        "PowerSource": "BATTERY",
    }
    freezer.tick(BATTERY_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(battery).state == "30"
