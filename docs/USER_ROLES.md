# User Roles

## Admin

- Dashboard and live monitoring
- View active alerts and full fault-response history
- Emergency trip
- Restore power after technician resolution
- Zone calibration
- User registry
- Audit / command log
- Fault/action CSV export
- Service ticket administration
- **Cannot ACK or RESOLVE technician fault alerts**

## Manager

- Dashboard and live monitoring
- View active alerts and full fault-response history
- Emergency trip
- Restore power after technician resolution
- Zone calibration
- Audit / command log
- Fault/action CSV export
- Service tickets
- **Cannot ACK or RESOLVE technician fault alerts**

## Technician

- Dashboard
- Alerts assigned to that technician's zone
- Browser/in-app fault assignment notification
- ACK assigned alerts
- RESOLVE assigned alerts after physical repair
- Assigned service tickets
- Can see their own recent resolved response history
- Cannot operate power controls
- Cannot calibrate zones
- Cannot manage users

## Viewer

- Dashboard monitoring only
- No ACK/RESOLVE
- No power controls
- No calibration
- No service ticket creation/closure
- No user administration

## Account blocking (changed)
- Only the **Manager** can block or unblock accounts (admin, technician, viewer/consumer). Enforced on the server (`/api/users/<id>/block`, `/api/users/<id>/unblock`).
- The **Admin** can create accounts but cannot block or unblock anyone, including themselves.
- Nobody can block their own account; managers cannot be blocked by this feature.
