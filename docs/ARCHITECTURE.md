# Architecture

## Field layer

Arduino UNO:

- reads Point A
- reads Point B
- reads ACS712
- performs automatic zero-current offset calibration with relay isolated
- performs adaptive Zone A/B/C signature calibration
- latches the original fault type and zone after protection trip
- drives relay, buzzer and LCD
- stores calibration data in EEPROM
- performs the final controlled restore test before keeping power ON

## Edge layer

The Edge Gateway is a local Windows PC process.

It:

- connects to Arduino over USB/COM
- reads telemetry and non-telemetry status messages
- sends telemetry/events to the Flask server
- claims queued commands so they are not fetched repeatedly
- forwards commands to Arduino
- reports delivery and Arduino acknowledgement
- automatically reconnects after serial/server errors

## Server layer

Flask provides:

- authentication
- role authorization
- CSRF-protected web actions
- idle session timeout
- live telemetry state
- alert generation and duplicate-alert prevention
- technician assignment
- service tickets
- audit events
- command queue with claim/retry lifecycle
- user registry
- edge authentication

## Web layer

The dashboard displays:

- nominal 5 V source and the physical corridor
- live Point A / Point B / current readings
- relay state and latched trip cause
- calibration progress
- current trend
- emergency alerts
- technician response
- service tickets
- audit/command logs

## Command authority

Admin:

- all controls
- user registry
- audit

Manager:

- power trip
- restore
- zone calibration
- alert management
- service management

Technician:

- assigned-zone alerts
- acknowledge/resolve assigned alerts
- assigned service tickets

Viewer:

- monitoring only

Power control and calibration are restricted at the server API, not only hidden in the frontend.

## Power restoration model

The server checks authorization and unresolved alerts. It does not expect a normal current value while the relay is still OFF.

The Arduino then performs the physical test:

`relay OFF -> RESTORE request -> relay ON briefly -> current check -> NORMAL = keep ON / unsafe = trip again`

This is suitable for the 5 V educational prototype but is not a certified protection scheme.
