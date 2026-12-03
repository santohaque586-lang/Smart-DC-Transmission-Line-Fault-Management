# Online Deployment

## Recommended topology

Internet browser
      |
    HTTPS
      |
Reverse proxy / WSGI
      |
Flask server
      |
Database
      ^
HTTPS|
Edge Gateway PC
      |
USB
      |
Arduino

## Local test first

Use:
SERVER_URL=http://127.0.0.1:5000
LOCAL_SERIAL=0

Run server and edge gateway on the same Windows PC.

## Online

A cloud/VPS deployment should use:
- domain name
- HTTPS certificate
- production WSGI server such as Gunicorn/waitress depending on platform
- reverse proxy
- firewall
- secure environment variables
- PostgreSQL or another production database
- backups
- monitoring

The Edge Gateway can then use:
SERVER_URL=https://your-domain.example

The browser also uses:
https://your-domain.example

Do not port-forward an Arduino COM port.

## Multiple sites

For multiple physical installations:
- give each gateway its own device credential
- include a device/site identifier in telemetry
- isolate commands by device/site
- store per-device audit records

This single-site prototype can be extended to that architecture.
