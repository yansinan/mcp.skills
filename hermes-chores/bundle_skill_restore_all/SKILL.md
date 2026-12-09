---
name: bundle-skill-restore-all
description: >-
  Alias for reset-bundle-skills; use the canonical skill for batch restore,
  optional-skill repair, and manifest baselining.
source: hermes
version: 1.1.0
metadata:
  hermes:
    tags: [hermes, skills, bundled-skills, restore, batch, deprecated]
    related_skills: [reset-bundle-skills]
---

# bundle-skill-restore-all — compatibility alias

This name is retained only for older references. Use **`reset-bundle-skills`** for every operation; do not maintain a second restore path.

```bash
PYTHONPATH=/home/dr/.hermes/hermes-agent \
  /home/dr/.hermes/hermes-agent/venv/bin/python \
  ~/.hermes/skills/local_share/hermes/reset-bundle-skills/scripts/reset_bundled_skills.py --restore
```

Dry-run: append `--dry-run`. Inspect drift: `hermes skills list-modified`.
