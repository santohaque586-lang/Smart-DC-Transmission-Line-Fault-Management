# Deployment Notes

For production:
- use a real WSGI server
- terminate TLS at a reverse proxy
- use a production database
- use environment variables/secrets
- do not use Flask development server as the public internet server

The included server is intended for local demonstration and as a reference architecture.
