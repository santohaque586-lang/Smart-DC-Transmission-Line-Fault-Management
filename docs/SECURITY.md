# Security Checklist

This project is an educational prototype. Before any networked or organizational deployment:

- [ ] Change all default user passwords.
- [ ] Set a long random `SECRET_KEY`.
- [ ] Set a long random `EDGE_DEVICE_TOKEN` and keep the same value on server and gateway.
- [ ] Use HTTPS behind a reverse proxy.
- [ ] Keep the Arduino COM port private to the edge PC.
- [ ] Do not expose Flask directly to the public internet.
- [ ] Restrict firewall access to the required server/gateway ports.
- [ ] Keep audit logs and backups.
- [ ] Consider MFA/SSO for real organizational use.
- [ ] Use PostgreSQL or another production database for serious multi-user deployment.
- [ ] Verify role restrictions before deployment.
- [ ] Verify CSRF protection on all authenticated state-changing web actions.
- [ ] Verify the one-hour idle session timeout.
- [ ] Rotate credentials if the project is copied or shared.

The project should never be treated as a safety-rated power-protection system.
