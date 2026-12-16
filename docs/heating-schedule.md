# Room heating schedules

The integration exposes the active weekly heating schedule of every Bosch
`RoomClimateControl` as a read-only diagnostic sensor. This uses the SHC's
local climate schedule endpoint
(`GET /climate/schedule/{device_id}/heating`, where `device_id` is the
`RoomClimateControl` device ID, not the room ID), which is not part of
Bosch's published OpenAPI description but is available on current
controllers.

## Sensor

Each room climate controller gets its own sensor on the same HA device. The
entity ID depends on the room name and the Home Assistant UI language (the
unique ID is stable, ending in `_heating_schedule`); with a German UI it looks
like:

```text
sensor.wohnzimmer_heizwochenplan
```

The entity state is the active schedule name when the controller reports one,
otherwise the Bosch schedule type (`custom` / `system`). Controllers usually
do not store a name for a schedule, so `custom` / `system` is the typical
state; the `schedule_type` attribute exposes the type explicitly either way.

Attributes:

- `active_schedule_id`: Bosch ID of the active schedule
- `schedule_type`: `SYSTEM` or `CUSTOM` when reported by the controller
- `weekly_profiles`: normalized switch points for the active schedule

`weekly_profiles` is a list of weekday entries. `day` is an English uppercase
weekday (`MONDAY` … `SUNDAY`); `start_time_minutes` is the minute of day
(0–1439) and `temperature` is in °C. Values outside these bounds, unknown
weekday names and non-finite temperatures are dropped rather than exposed:

```json
[
  {
    "day": "MONDAY",
    "switch_points": [
      {"start_time_minutes": 0, "temperature": 21.0},
      {"start_time_minutes": 360, "temperature": 23.0}
    ]
  }
]
```

The schedule is fetched once when the entity is added and then at most once
every 15 minutes per room; it is read-only. Failed or invalid fetches are
retried at the same 15-minute cadence (not on every poll): the last valid
schedule stays visible, the first failure of a streak is logged as a warning
and the entity is `unavailable` only until the first successful fetch.
`weekly_profiles` is deliberately excluded from the recorder history; it is
available as a live state attribute for dashboards and templates. Existing
setpoint changes continue to arrive through the normal SHC push stream.

### Device view

The sensor appears on the room's `RoomClimateControl` device alongside the
climate controls and diagnostics:

![Heating schedule sensor on the device page](images/bosch-shc-device-info.png)

_The screenshot uses a shortened SHC identifier and an example schedule name.
Most controllers report no schedule name; the state then shows the schedule
type (`custom` / `system`) instead, which is also exposed as the
`schedule_type` attribute._

In the entity's three-dot menu, **Details** shows the current state and the
attributes, including the `weekly_profiles` switch-point list:

![Heating schedule sensor details with weekly_profiles](images/bosch-shc-sensor-details.png)

_The screenshot uses an example schedule name; `weekly_profiles` is visible as
the list of weekday profiles below the other attributes._

## Dashboard card

The repository includes an optional read-only Lovelace card that renders the
active weekly profiles as seven day rows with time blocks and a marker for
today and the current time:

![Weekly heating schedule card](images/heating-schedule-card.png)

To install it manually:

1. Copy `docs/examples/bosch_weekly_schedule_card.js` to
   `<config>/www/bosch_weekly_schedule_card.js`.
2. Add it as a **JavaScript module** resource in Home Assistant
   (**Settings → Dashboards → Resources**):

   ```text
   /local/bosch_weekly_schedule_card.js
   ```

3. Add the card to a dashboard (replace the entity with your room's schedule
   entity — entity IDs depend on the UI language):

   ```yaml
   type: custom:bosch-weekly-schedule-card
   entity: sensor.wohnzimmer_heizwochenplan
   title: Bosch-Heizplan Wohnzimmer
   ```

The card only displays the values from `weekly_profiles`; it does not edit or
write the Bosch schedule. The screenshot above uses example data.

## Using the profile in templates

Because `weekly_profiles` contains plain switch points, it can be consumed by
template sensors or other Home Assistant helpers, for example to derive a
comfort window and pass a schedule-like sensor to another integration. The
sensor itself does not modify the Bosch controller's schedule.
