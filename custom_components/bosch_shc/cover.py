"""Platform for cover integration."""

from __future__ import annotations

from typing import Any

from boschshcpy import (
    KeypadService,
    SHCMicromoduleBlinds,
    SHCMicromoduleShutterControl,
    SHCSession,
    ShutterControlService,
)
from boschshcpy.device import SHCDevice
from boschshcpy.exceptions import SHCException
from homeassistant.components import cover as ha_cover
from homeassistant.components.cover import (
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .const import DOMAIN, LOGGER
from .entity import SHCEntity, async_migrate_to_new_unique_id, device_excluded

if hasattr(ha_cover, "CoverServiceArgument"):
    _ARG_POSITION: str = ha_cover.CoverServiceArgument.POSITION
    _ARG_TILT_POSITION: str = ha_cover.CoverServiceArgument.TILT_POSITION
else:
    # Keep the action keys available on older supported Home Assistant versions.
    _ARG_POSITION = "position"
    _ARG_TILT_POSITION = "tilt_position"


PARALLEL_UPDATES = 1

# #406: seconds to wait for the SHC's own push before force-refreshing;
# real full travel tops out ~25-30s (#396 calibration rawscans).
STUCK_STATE_TIMEOUT = 90


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the SHC cover platform."""
    entities = []
    session: SHCSession = config_entry.runtime_data.session

    for cover in list(session.device_helper.shutter_controls) + list(
        session.device_helper.micromodule_shutter_controls
    ):
        if device_excluded(cover, config_entry.options):
            continue
        await async_migrate_to_new_unique_id(hass, Platform.COVER, device=cover)
        entities.append(
            ShutterControlCover(
                device=cover,
                entry_id=config_entry.entry_id,
            )
        )

    for blind in session.device_helper.micromodule_blinds:
        if device_excluded(blind, config_entry.options):
            continue
        await async_migrate_to_new_unique_id(hass, Platform.COVER, device=blind)
        entities.append(
            BlindsControlCover(
                device=blind,
                entry_id=config_entry.entry_id,
            )
        )

    if entities:
        async_add_entities(entities)


class ShutterControlCover(SHCEntity, CoverEntity):  # type: ignore[misc]
    """Representation of a SHC shutter control device."""

    _attr_supported_features = (
        CoverEntityFeature.OPEN
        | CoverEntityFeature.CLOSE
        | CoverEntityFeature.STOP
        | CoverEntityFeature.SET_POSITION
    )

    _current_operation_state = None
    _target_position = None
    _last_position = None
    _skip_update = False
    _app_command = False
    _stuck_check_unsub: CALLBACK_TYPE | None = None
    # Keypad state is sticky on the SHC — these track whether the reported press
    # belongs to the movement running now (see _refresh_keypad_event_state, #385).
    _last_keypad_timestamp: int | None = None
    _keypad_event_pending = False

    def __init__(self, device: SHCDevice, entry_id: str) -> None:
        """Initialize the shutter control cover.

        This entity class is shared by two device buckets: the plain
        `shutter_controls` (e.g. BBL, `SHCShutterControl`) and the
        `micromodule_shutter_controls` (`SHCMicromoduleShutterControl`, which
        also exposes the Keypad-derived `eventtype`/`keycode` used by the
        MICROMODULE_SHUTTER branches below). Narrowing to the richer
        micromodule subtype here — the same one-line-redeclaration pattern
        used elsewhere in this codebase (see valve.py's `SHCValve`) — covers
        every attribute this class touches; the `device_model` checks already
        guard runtime access to the micromodule-only attributes for plain
        `SHCShutterControl` instances.
        """
        # Seeded before super().__init__ (which calls _update_attr): the press
        # the SHC still reports at startup is historical, not a fresh one.
        self._last_keypad_timestamp = getattr(device, "eventtimestamp", None)
        super().__init__(device, entry_id)
        self._device: SHCMicromoduleShutterControl = device  # type: ignore[assignment]

    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe from SHC events and cancel any pending stuck-check."""
        await super().async_will_remove_from_hass()
        self._cancel_stuck_check()

    def _cancel_stuck_check(self) -> None:
        if self._stuck_check_unsub is not None:
            self._stuck_check_unsub()
            self._stuck_check_unsub = None

    def _schedule_stuck_check(self) -> None:
        """Arm a one-shot force-refresh in case the SHC's terminal push never arrives (#406)."""
        self._cancel_stuck_check()
        if self.hass is None:
            # Not yet (or no longer) added to hass — e.g. direct unit-test
            # construction without the full entity-platform lifecycle.
            return
        self._stuck_check_unsub = async_call_later(
            self.hass, STUCK_STATE_TIMEOUT, self._async_check_stuck
        )

    async def _async_check_stuck(self, _now: Any) -> None:
        """Force-refresh via direct GET, bypassing long-poll (#183 fire_callbacks=True mechanism)."""
        self._stuck_check_unsub = None
        # Without this, a STOPPED from the forced refresh below hits the
        # untrusted "first echo" branch and stays stuck anyway (#406 review).
        self._skip_update = False
        try:
            await self._device.async_update(fire_callbacks=True)
        except SHCException as err:
            LOGGER.debug(
                "Stuck-state refresh failed for %s, retrying later: %s",
                self._device.name,
                err,
            )
            self._schedule_stuck_check()
            return
        # Still genuinely moving/calibrating (a real slow shutter, not a
        # dropped push) — re-arm rather than leaving it unmonitored.
        if self._current_operation_state in (
            ShutterControlService.State.MOVING,
            ShutterControlService.State.OPENING,
            ShutterControlService.State.CLOSING,
            ShutterControlService.State.CALIBRATING,
        ):
            self._schedule_stuck_check()

    def _micromodule_keypad_switch_off(self) -> None:
        if self._device.device_model == "MICROMODULE_SHUTTER":
            # Some MICROMODULE_SHUTTER devices expose no Keypad service (no
            # physical wall switch wired). On the released lib the eventtype
            # setter then dereferences a None keypad service and open/close/
            # stop crash with "'NoneType' object has no attribute 'eventType'"
            # (issue #318). eventType is only local bookkeeping for the
            # physical-switch direction logic, so skipping it is safe.
            # A HA command defines its own direction, so it supersedes any
            # pending physical press (#385).
            self._keypad_event_pending = False
            if getattr(self._device, "_keypad_service", None) is None:
                return
            # Stopping a micromodule shutter requires setting the eventtype to SWITCH_OFF, in case the manual switch was not put to off position
            self._device.eventtype = KeypadService.KeyEvent.SWITCH_OFF

    def _refresh_keypad_event_state(
        self, previous_operation_state: ShutterControlService.State | None
    ) -> None:
        """Track whether the reported Keypad press belongs to the current move.

        The SHC's Keypad service is sticky: it keeps reporting the last
        physical button press forever (and replays it on every long-poll
        resubscribe). Without this gate, the keycode-based direction detection
        below would apply that press to every later Bosch-app-, scenario- or
        routine-triggered movement as well — issue #385, where a shutter closed
        by a Bosch app scenario kept showing "opening" because the last
        physical press had been an open press.

        A NEW eventTimestamp therefore arms the press ("it belongs to the
        movement starting now"), and the end of a movement consumes it again.
        Consumption deliberately keys off the PREVIOUS state: a press arrives
        while the shutter is still STOPPED (its Keypad long-poll event can even
        overtake the ShutterControl one), so clearing on every STOPPED update
        would discard it before the movement starts.

        Residual, unchanged from before: a press that *stops* a movement is
        indistinguishable from one that starts one when its Keypad event
        arrives after the STOPPED update, so it stays armed for the next move.
        It is one-shot — the next completed movement consumes it — and a
        freshness window on eventTimestamp was deliberately NOT used to close
        it, since that would make the working physical-switch path depend on
        SHC-vs-HA clock agreement.
        """
        if self._device.device_model != "MICROMODULE_SHUTTER":
            return
        keypad_timestamp = getattr(self._device, "eventtimestamp", None)
        if keypad_timestamp != self._last_keypad_timestamp:
            self._last_keypad_timestamp = keypad_timestamp
            self._keypad_event_pending = True
        elif (
            self._current_operation_state is ShutterControlService.State.STOPPED
            and previous_operation_state
            in (
                ShutterControlService.State.MOVING,
                ShutterControlService.State.OPENING,
                ShutterControlService.State.CLOSING,
                # endPositionAutoDetect devices end MOVING -> CALIBRATING ->
                # STOPPED; without this the press would stay armed.
                ShutterControlService.State.CALIBRATING,
            )
        ):
            self._keypad_event_pending = False

    def _update_attr(self) -> None:
        """Recomputes the attributes values either at init or when the device state changes."""
        previous_operation_state = self._current_operation_state
        self._attr_current_cover_position = self.current_cover_position
        self._current_operation_state = self._device.operation_state
        self._refresh_keypad_event_state(previous_operation_state)

        if self._current_operation_state is ShutterControlService.State.CALIBRATING:
            # A real, separate operationState (APK ground-truth) entered during
            # an end-position auto-detect run. There is no meaningful open/close
            # direction during calibration, and without this branch the flags
            # simply freeze at whatever they held before calibration started,
            # since none of the other branches below match this state.
            self._attr_is_closing = False
            self._attr_is_opening = False

        if self._current_operation_state is ShutterControlService.State.STOPPED:
            if not self._skip_update:
                # Only clear direction on a trusted STOPPED — an unreliable
                # HA-command echo (_skip_update) must not wipe it early.
                self._attr_is_closing = False
                self._attr_is_opening = False
                # Refresh the reference position on every rest for level-based
                # devices, so the next movement's direction is computed against the
                # actual resting position. This must include physical-switch moves
                # of MICROMODULE shutters/blinds: MICROMODULE_BLINDS has no keycode
                # direction branch at all, and a MICROMODULE_SHUTTER's Keypad event
                # falls back to this reference whenever its keycode isn't 1/2 (SWITCH_ON
                # and PRESS_SHORT both hit the keycode branch directly since #385/#294).
                if (
                    self._device.device_model
                    in ("BBL", "MICROMODULE_SHUTTER", "MICROMODULE_BLINDS")
                    or self._app_command
                ):
                    self._last_position = self.current_cover_position
                    self._app_command = False
                # A trusted STOPPED means the SHC did confirm completion —
                # the #406 safety net below is no longer needed for this move.
                self._cancel_stuck_check()
            else:
                # In case of HA commands, the first STOPPED state is not reliable, so we skip it and reset the flag for the next update
                self._skip_update = False

            # Initialize the last position for MM at start
            if self._last_position is None:
                self._last_position = self.current_cover_position

        if self._current_operation_state is ShutterControlService.State.MOVING:
            if self._device.device_model == "BBL":
                self._target_position = round(self._device.level * 100.0)
                if self._last_position is not None:
                    if self._target_position > self._last_position:
                        self._attr_is_closing = False
                        self._attr_is_opening = True
                    elif self._target_position < self._last_position:
                        self._attr_is_closing = True
                        self._attr_is_opening = False
            elif self._device.device_model == "MICROMODULE_SHUTTER":
                # SWITCH_ON (rocker) / PRESS_SHORT (PUSHBUTTON) / PRESS_LONG
                # (detached long-press pair, #385) all share keycode 1=open/2=close.
                if (
                    self._keypad_event_pending
                    and self._device.eventtype
                    in (
                        KeypadService.KeyEvent.SWITCH_ON,
                        KeypadService.KeyEvent.PRESS_SHORT,
                        KeypadService.KeyEvent.PRESS_LONG,
                    )
                    and self._device.keycode == 1
                ):
                    # When the event is triggered by the physical switch, we can determine the movement direction based on the keycode (1 for open, 2 for close), as the level attribute is not reliable during movement
                    self._last_position = round(self._device.level * 100.0)
                    self._attr_is_closing = False
                    self._attr_is_opening = True
                    self._target_position = 100
                elif (
                    self._keypad_event_pending
                    and self._device.eventtype
                    in (
                        KeypadService.KeyEvent.SWITCH_ON,
                        KeypadService.KeyEvent.PRESS_SHORT,
                        KeypadService.KeyEvent.PRESS_LONG,
                    )
                    and self._device.keycode == 2
                ):
                    self._last_position = round(self._device.level * 100.0)
                    self._attr_is_closing = True
                    self._attr_is_opening = False
                    self._target_position = 0
                else:
                    self._target_position = round(self._device.level * 100.0)
                    if self._last_position is not None:
                        if self._target_position > self._last_position:
                            self._attr_is_closing = False
                            self._attr_is_opening = True
                        elif self._target_position < self._last_position:
                            self._attr_is_closing = True
                            self._attr_is_opening = False

            elif self._device.device_model == "MICROMODULE_BLINDS":
                self._target_position = round(self._device.level * 100.0)
                if self._last_position is not None:
                    if self._target_position > self._last_position:
                        self._attr_is_closing = False
                        self._attr_is_opening = True
                    elif self._target_position < self._last_position:
                        self._attr_is_closing = True
                        self._attr_is_opening = False

            else:
                # for other devices, we cannot determine the movement direction, so we set both to None
                LOGGER.debug(
                    "Cannot determine movement direction for %s", self._device.name
                )
                self._attr_is_closing = None  # type: ignore[assignment]
                self._attr_is_opening = None  # type: ignore[assignment]

        # Shutter Control II devices (MICROMODULE_BLINDS / MICROMODULE_SHUTTER)
        # report the movement direction DIRECTLY via operationState — the Bosch
        # spec enum is [STOPPED, OPENING, CLOSING] and they never emit MOVING
        # (Shutter-II-local-openapi-v3.yml). The STOPPED/MOVING branches above
        # therefore never matched these states, so physical-switch and Bosch-app
        # moves left is_opening/is_closing unset while HA-initiated moves (which
        # set the flags directly in open_cover/close_cover) looked correct — the
        # exact direction symptom in issue #100. We set ONLY the direction flags
        # here: it is purely additive (handles states that previously fell
        # through) and deliberately does not touch _target_position, so the
        # position-during-move display is unchanged for all models.
        if self._current_operation_state is ShutterControlService.State.OPENING:
            self._attr_is_opening = True
            self._attr_is_closing = False

        if self._current_operation_state is ShutterControlService.State.CLOSING:
            self._attr_is_closing = True
            self._attr_is_opening = False

    @property
    def device_class(self) -> CoverDeviceClass | None:
        """Return the device class (awning or shutter)."""
        return (
            CoverDeviceClass.AWNING
            if self._device.device_model == "MICROMODULE_AWNING"
            else CoverDeviceClass.SHUTTER
        )

    @property
    def current_cover_position(self) -> int:
        """Return the current or target cover position."""
        if self._device.device_model == "MICROMODULE_SHUTTER":
            if self._device.operation_state is ShutterControlService.State.STOPPED:
                return round(float(self._device.level) * 100.0)
            # Shutter-II reports OPENING/CLOSING directly, never MOVING, so a
            # move started via the Bosch app or a physical switch (_app_command
            # unset) must use the live level, not a stale HA-side target.
            if self._app_command and self._target_position is not None:
                return self._target_position
            return round(float(self._device.level) * 100.0)
        # for BBL devices, we can rely on the level attribute to determine the current position, even when moving
        return round(float(self._device.level) * 100.0)

    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop the cover."""
        self._micromodule_keypad_switch_off()
        try:
            await self._device.async_stop()
        except SHCException as err:
            raise HomeAssistantError(
                f"Failed to stop {self._device.name}: {err}",
                translation_domain=DOMAIN,
                translation_key="cover_action_failed",
            ) from err
        self._attr_is_opening = False
        self._attr_is_closing = False
        self._skip_update = True
        self._app_command = True
        self._cancel_stuck_check()

    @property
    def is_closed(self) -> bool:
        """Return if the cover is closed or not."""
        return bool(
            self._device.operation_state is ShutterControlService.State.STOPPED
            and self._device.level == 0.0
        )

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the cover."""
        self._micromodule_keypad_switch_off()
        # Live level, not current_cover_position (#395: that echoes a
        # still-in-flight prior command's own target while _app_command is set).
        self._last_position = round(float(self._device.level) * 100.0)
        try:
            await self._device.async_set_level(1.0)
        except SHCException as err:
            raise HomeAssistantError(
                f"Failed to open {self._device.name}: {err}",
                translation_domain=DOMAIN,
                translation_key="cover_action_failed",
            ) from err
        self._attr_is_opening = True
        self._attr_is_closing = False
        self._target_position = 100
        self._skip_update = True
        self._app_command = True
        self._schedule_stuck_check()

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close cover."""
        self._micromodule_keypad_switch_off()
        self._last_position = round(float(self._device.level) * 100.0)
        try:
            await self._device.async_set_level(0.0)
        except SHCException as err:
            raise HomeAssistantError(
                f"Failed to close {self._device.name}: {err}",
                translation_domain=DOMAIN,
                translation_key="cover_action_failed",
            ) from err
        self._attr_is_closing = True
        self._attr_is_opening = False
        self._target_position = 0
        self._skip_update = True
        self._app_command = True
        self._schedule_stuck_check()

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Move the cover to a specific position."""
        if self._device.device_model == "MICROMODULE_SHUTTER":
            self._micromodule_keypad_switch_off()
        self._last_position = round(float(self._device.level) * 100.0)
        position = kwargs[_ARG_POSITION]
        try:
            await self._device.async_set_level(position / 100.0)
        except SHCException as err:
            raise HomeAssistantError(
                f"Failed to set position for {self._device.name}: {err}",
                translation_domain=DOMAIN,
                translation_key="cover_action_failed",
            ) from err
        # Direction vs. the live baseline above (#395: a no-op override,
        # e.g. re-asserting a limit already met, must clear stale flags).
        if position > self._last_position:
            self._attr_is_opening = True
            self._attr_is_closing = False
        elif position < self._last_position:
            self._attr_is_closing = True
            self._attr_is_opening = False
        else:
            self._attr_is_opening = False
            self._attr_is_closing = False
        self._target_position = position
        self._skip_update = True
        self._app_command = True
        self._schedule_stuck_check()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        return {
            "operation_state": self._device.operation_state.name,
        }


class BlindsControlCover(ShutterControlCover, CoverEntity):  # type: ignore[misc]
    """Representation of a SHC blinds cover device."""

    _attr_device_class = CoverDeviceClass.BLIND
    _attr_supported_features = (
        CoverEntityFeature.OPEN
        | CoverEntityFeature.CLOSE
        | CoverEntityFeature.CLOSE_TILT
        | CoverEntityFeature.OPEN_TILT
        | CoverEntityFeature.SET_TILT_POSITION
        | CoverEntityFeature.SET_POSITION
        | CoverEntityFeature.STOP
        | CoverEntityFeature.STOP_TILT
    )

    def __init__(self, device: SHCDevice, entry_id: str) -> None:
        """Initialize the blinds control cover, narrowed to SHCMicromoduleBlinds.

        Adds `current_angle`/`async_set_target_angle`/`async_stop_blinds` on
        top of the parent's `SHCMicromoduleShutterControl` narrowing.
        """
        super().__init__(device, entry_id)
        self._device: SHCMicromoduleBlinds = device  # type: ignore[assignment]

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the cover (lift) via ShutterControl.level."""
        # See ShutterControlCover.async_open_cover (#395).
        self._last_position = round(float(self._device.level) * 100.0)
        try:
            await self._device.async_set_level(1.0)
        except SHCException as err:
            raise HomeAssistantError(
                f"Failed to open {self._device.name}: {err}",
                translation_domain=DOMAIN,
                translation_key="cover_action_failed",
            ) from err
        self._attr_is_opening = True
        self._attr_is_closing = False
        self._target_position = 100
        self._skip_update = True
        self._app_command = True
        self._schedule_stuck_check()

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close cover (lift) via ShutterControl.level."""
        self._last_position = round(float(self._device.level) * 100.0)
        try:
            await self._device.async_set_level(0.0)
        except SHCException as err:
            raise HomeAssistantError(
                f"Failed to close {self._device.name}: {err}",
                translation_domain=DOMAIN,
                translation_key="cover_action_failed",
            ) from err
        self._attr_is_closing = True
        self._attr_is_opening = False
        self._target_position = 0
        self._skip_update = True
        self._app_command = True
        self._schedule_stuck_check()

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Move the cover (lift) to a specific position via ShutterControl.level."""
        self._last_position = round(float(self._device.level) * 100.0)
        position = kwargs[_ARG_POSITION]
        try:
            await self._device.async_set_level(position / 100.0)
        except SHCException as err:
            raise HomeAssistantError(
                f"Failed to set position for {self._device.name}: {err}",
                translation_domain=DOMAIN,
                translation_key="cover_action_failed",
            ) from err
        # See ShutterControlCover.async_set_cover_position (#395).
        if position > self._last_position:
            self._attr_is_opening = True
            self._attr_is_closing = False
        elif position < self._last_position:
            self._attr_is_closing = True
            self._attr_is_opening = False
        else:
            self._attr_is_opening = False
            self._attr_is_closing = False
        self._target_position = position
        self._skip_update = True
        self._app_command = True
        self._schedule_stuck_check()

    @property
    def current_cover_position(self) -> int:
        """Return the current cover (lift) position from ShutterControl.level.

        Issue #100 ("fully up shows 0%", reporter-confirmed on a DEGREE_180
        MICROMODULE_BLINDS, dev 6c5cb1…): venetian blinds expose THREE services
        - ShutterControl (level = the live lift, 1=up/open .. 0=down/closed),
          operationState only ever STOPPED/MOVING (never directional);
        - BlindsControl (currentAngle = slat tilt); and
        - BlindsSceneControl (level/angle = the last *scene* values, not the
          live lift).
        The previous code read the lift from blinds_level
        (BlindsSceneControl.level), which on this device sat at 0.0 while the
        blind was fully up -> HA showed 0% for a fully-open blind. The authori-
        tative lift is ShutterControl.level (inherited self._device.level), the
        same source the parent ShutterControlCover uses for non-
        MICROMODULE_SHUTTER models, so this also matches the BBL mapping. Tilt
        stays on BlindsControl (see current_cover_tilt_position).
        """
        return round(float(self._device.level) * 100.0)

    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop the cover using the blind-specific stop endpoint."""
        try:
            await self._device.async_stop_blinds()
        except SHCException as err:
            raise HomeAssistantError(
                f"Failed to stop {self._device.name}: {err}",
                translation_domain=DOMAIN,
                translation_key="cover_action_failed",
            ) from err
        self._attr_is_opening = False
        self._attr_is_closing = False
        self._skip_update = True
        self._app_command = True
        self._cancel_stuck_check()

    async def async_stop_cover_tilt(self, **kwargs: Any) -> None:
        """Stop the cover tilt.

        Same physical endpoint as async_stop_cover() (halts the lift, not
        just the tilt motor), so it clears is_opening/is_closing the same way.
        """
        try:
            await self._device.async_stop_blinds()
        except SHCException as err:
            raise HomeAssistantError(
                f"Failed to stop {self._device.name}: {err}",
                translation_domain=DOMAIN,
                translation_key="cover_action_failed",
            ) from err
        self._attr_is_opening = False
        self._attr_is_closing = False
        self._skip_update = True
        self._app_command = True
        self._cancel_stuck_check()

    @property
    def current_cover_tilt_position(self) -> int:
        """Return the current cover tilt position."""
        return round((1.0 - float(self._device.current_angle)) * 100.0)

    async def async_open_cover_tilt(self, **kwargs: Any) -> None:
        """Open the cover tilt."""
        try:
            await self._device.async_set_target_angle(1.0 - 1.0)
        except SHCException as err:
            raise HomeAssistantError(
                f"Failed to open tilt for {self._device.name}: {err}",
                translation_domain=DOMAIN,
                translation_key="cover_action_failed",
            ) from err

    async def async_close_cover_tilt(self, **kwargs: Any) -> None:
        """Close cover tilt."""
        try:
            await self._device.async_set_target_angle(1.0 - 0.0)
        except SHCException as err:
            raise HomeAssistantError(
                f"Failed to close tilt for {self._device.name}: {err}",
                translation_domain=DOMAIN,
                translation_key="cover_action_failed",
            ) from err

    async def async_set_cover_tilt_position(self, **kwargs: Any) -> None:
        """Move the cover tilt to a specific position."""
        tilt_position = kwargs[_ARG_TILT_POSITION]
        try:
            await self._device.async_set_target_angle(1.0 - (tilt_position / 100.0))
        except SHCException as err:
            raise HomeAssistantError(
                f"Failed to set tilt position for {self._device.name}: {err}",
                translation_domain=DOMAIN,
                translation_key="cover_action_failed",
            ) from err
