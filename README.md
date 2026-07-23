# Crab Fit Agent Skill

An unofficial community [Agent Skill](https://agentskills.io/) for creating [Crab Fit](https://crab.fit/) availability polls and summarizing the best meeting times.

The skill gives an agent a safe, repeatable workflow to:

- Create polls from local-time windows or exact candidate times.
- Convert IANA timezones correctly and reject ambiguous daylight-saving times.
- Return a shareable poll link and draft invitation copy.
- Rank individual times or contiguous windows from participant responses.

It does not enter participant availability, send invitations, or create calendar events.

## Install

Install directly from GitHub with the Skills CLI:

```bash
npx skills add Tien-Cheng/crab-fit
```

Python 3.11 or later is required at runtime. The client uses only the Python standard library and Crab Fit's public API, so no API key or package installation is needed.

## Examples

Once installed, ask an agent:

> Create a Crab Fit poll called “Quarterly planning” for July 30 and 31, 2026, from 9:00 to 11:00 in Asia/Singapore, with 30-minute choices.

> Check this Crab Fit poll and show the five best one-hour windows: https://crab.fit/example-123456

For direct CLI use from the skill directory:

```bash
python3 scripts/crab_fit.py create \
  --name "Quarterly planning" \
  --timezone Asia/Singapore \
  --window 2026-07-30T09:00/2026-07-30T11:00 \
  --window 2026-07-31T09:00/2026-07-31T11:00 \
  --interval-minutes 30

python3 scripts/crab_fit.py results EVENT_ID_OR_URL \
  --duration-minutes 60 \
  --top 5
```

Pass `--json` to either command for structured output. Pass `--dry-run` to `create` to validate and preview the payload without creating a poll. Set `CRAB_FIT_API_BASE_URL` and `CRAB_FIT_WEB_BASE_URL` to target a self-hosted or test instance.

## Privacy and behavior

Crab Fit polls do not require credentials. Anyone who has a poll link can access it, so use a neutral title and do not put sensitive information in it. Crab Fit states that events are deleted after three months of inactivity.

Creation requests are sent once. The client does not automatically retry `POST /event` because the API offers no idempotency key and a retry could create a duplicate. Read-only result requests may use bounded retries for transient failures.

## Upstream and license

This project is an independent client of Crab Fit's public v3 API. It is not affiliated with or endorsed by Crab Fit. Crab Fit is created by Ben Grant and its source is available at [GRA0007/crab.fit](https://github.com/GRA0007/crab.fit) under GPL-3.0.

This Agent Skill is licensed under the [Apache License 2.0](LICENSE).
