# Room heating schedules

The integration exposes the active weekly heating schedule of every Bosch
`RoomClimateControl` as a read-only diagnostic sensor. This uses the SHC's
local climate schedule endpoint (`GET /climate/schedule/{room_id}/heating`),
which is not part of Bosch's published OpenAPI description but is available on
current controllers.

## Sensor

Each room climate controller gets its own sensor on the same HA device:

```text
sensor.<room>_heizwochenplan
```

The entity state is the active schedule name (for example a custom schedule
name), or its Bosch schedule type (`system` / `custom`) when no name is set.

Attributes:

- `active_schedule_id`: Bosch ID of the active schedule
- `schedule_type`: `SYSTEM` or `CUSTOM` when reported by the controller
- `weekly_profiles`: normalized switch points for the active schedule

`weekly_profiles` is a list of weekday entries. `day` is an English uppercase
weekday (`MONDAY` … `SUNDAY`); `start_time_minutes` is the minute of day
(0–1439) and `temperature` is in °C:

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

The schedule is fetched at most once every 15 minutes per room and is
read-only. `weekly_profiles` is deliberately excluded from the recorder
history; it is available as a live state attribute for dashboards and
templates. Existing setpoint changes continue to arrive through the normal
SHC push stream.

### Device view

The sensor appears on the room's `RoomClimateControl` device alongside the
climate controls and diagnostics:

![Heating schedule sensor on the device page](images/bosch-shc-device-info.png)

_The screenshot uses a shortened SHC identifier and an example schedule name._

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

3. Add the card to a dashboard:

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
