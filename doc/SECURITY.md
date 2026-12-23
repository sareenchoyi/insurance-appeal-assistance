# Database security model

Principle: the AI agent is kept safe by what the database allows, not by what a prompt asks it to do.
A prompt can be ignored, overridden or tricked. A permission that SQL Server refuses cannot.

## Layers
| Layer | What it does |
|---|---|
| Curated views | The agent sees only `APPEAL_VIEWS` (3 views) and `SOP_VIEWS.ACTIVE_CHUNKS`. The raw table, clean tables and SOP tables are not visible to it |
| Roles | Permissions sit on roles, not on users. A login does nothing until it is a member of a role |
| Separate logins | The agent reads. A different login writes the audit log. Neither can do the other's job |
| Explicit denies | Each role is denied everything outside its job, so a later grant by mistake would not open access |
| Query guard (in the app) | One SELECT only, views only, row limit, timeout. This is a second line of defence, not the first |

## Who can do what
| Principal | Role | Can | Cannot |
|---|---|---|---|
| `appeal_agent` | `appeal_reader_role` | SELECT on `APPEAL_VIEWS.*` and `SOP_VIEWS.*` | Read raw, clean, SOP or audit tables. INSERT, UPDATE, DELETE, DROP, CREATE anything. Impersonate. See other databases. Read server state or password hashes. Run `xp_cmdshell` |
| `appeal_logger` | `appeal_audit_writer_role` | INSERT into `AUDIT.CHAT_LOG` | Read anything, including the log. UPDATE or DELETE. Touch any other schema |
| `sa` | sysadmin | Everything | Used only for setup, loading and tests. Never given to the app |

Views read tables they have no access to through ownership chaining: the views and the clean tables share an owner (`dbo`), so SQL Server does not recheck the caller's rights on the underlying tables.

## How it is checked
`python scripts/test_security.py` runs 50 checks as the real logins, including:
- reads that must work and reads that must be refused
- every kind of write, drop and create
- role membership, and that no permission is granted to a user directly
- that removing the agent from its role removes its access, and restoring it brings it back
- impersonation, `xp_cmdshell`, other databases and server state

`python scripts/setup_security.py` re-applies the whole model in one transaction, so it is safe to rerun.

## Known limits
- The app process holds both the reader and the logger credentials. A bug in the app itself could misuse either. The log is not tamper-proof against someone who controls the app's credentials.
- Query cost is limited in the app (timeout, row limit), not by SQL Server. Resource Governor was not used: it edits `master` and is not in every edition.
- A login can always see its own metadata, and SQL Server's built-in system objects in `msdb` and `master` stay visible. No user data there was readable in testing.
- The local container runs the Developer edition, which is not licensed for production.
- Passwords come from `.env`. They do not expire, so rotate them by editing `.env` and rerunning `setup_security.py`.
- Before deploying to EC2: use a separate admin login for loading, disable `sa`, and keep port 1433 closed to the internet.
