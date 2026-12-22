# DevOps Automation Toolkit

Sanitized production-grade Linux, Ansible, rootless Podman, backup verification, and alerting automation extracted from my self-hosted infrastructure cluster.

## What's Included

- **`ansible/`** — Idempotent playbooks for Debian/Ubuntu Raspberry Pi & Linux nodes: base bootstrap, rootless Podman + systemd linger, user Podman socket activation, and cgroup memory tuning.
- **`watchdog/`** — Zero-dependency Python 3 standard-library node & systemd failure watchdog (~10 MiB RAM footprint) with anti-spam state machine, mDNS + fallback IP probing, and Pushover alerting.
- **`backup/`** — Calendar retention planner and SHA-256 snapshot integrity verifier with automated unit tests.

## Quick Verification

```bash
# Run watchdog unit tests
python3 -m unittest discover -s watchdog/tests -v

# Run backup retention & verification tests
python3 -m pytest backup/tests -v

# Syntax-check Ansible playbooks (requires ansible-core)
(cd ansible && for p in playbooks/*.yaml; do ansible-playbook --syntax-check "$p"; done)
```

> All hostnames, usernames (`opsuser`), and RFC 5737 documentation IPs (`192.0.2.x`) are sanitized placeholders.
