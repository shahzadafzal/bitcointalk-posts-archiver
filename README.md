# bitcointalk-posts-archiver

Download every post of a [bitcointalk.org](https://bitcointalk.org) user (profile → *Show posts*) into a local SQL Server table, then keep it up to date with quick incremental runs.

- Give it a profile link; it reads the user id from the link and the name from the profile page, and asks you to confirm the name.
- Safe to re-run: posts already in the table (same link) are skipped.
- Retries on forum "busy" pages instead of stopping early; if it does give up, it prints the exact command to resume.
- Prints the full command for the next incremental update when it finishes.

## Requirements

- Python 3.10+
- SQL Server (Express is fine) and [ODBC Driver 18 (or 17) for SQL Server](https://learn.microsoft.com/sql/connect/odbc/download-odbc-driver-for-sql-server)
- The database must exist; the `dbo.posts` table is created on first run.

## Setup

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

Optional: set your database defaults once, so you don't have to pass them every run (open a new terminal afterwards):

```powershell
setx BTT_DB_SERVER "YOURPC\SQLEXPRESS"
setx BTT_DB_NAME "bitcointalk"
setx BTT_DB_USER "your_sql_login"
```

| Variable | Default | Used for |
|---|---|---|
| `BTT_DB_SERVER` | `localhost\SQLEXPRESS` | `--server` |
| `BTT_DB_NAME` | `bitcointalk` | `--database` |
| `BTT_DB_USER` | *(none)* | `--db-user` |
| `BTT_DB_PASSWORD` | *(prompted)* | `--password` |

Or skip the SQL login and use your Windows account with `--windows-auth`.

## Usage

Put the link in quotes: in PowerShell the `;` otherwise ends the command.

First full download:

```powershell
.venv\Scripts\python btt_posts.py --profile "https://bitcointalk.org/index.php?action=profile;u=976210"
```

Later, fetch only new posts (starts at the newest post and stops at the first page that contains a post already in the database):

```powershell
.venv\Scripts\python btt_posts.py --profile "https://bitcointalk.org/index.php?action=profile;u=976210" --incremental
```

Try it without touching the database:

```powershell
.venv\Scripts\python btt_posts.py --profile "https://bitcointalk.org/index.php?action=profile;u=976210" --dry-run --end-page 1
```

### Options

| Option | Meaning |
|---|---|
| `--profile LINK` | Profile link, or just the user id number |
| `--incremental` | Stop at the first page with an already-saved post |
| `--start-page N`, `--end-page N` | Page range (20 posts per page; `--end-page 0` = last page) |
| `--yes` | Accept the name from the profile page without asking (scheduled runs) |
| `--username NAME` | Use this name instead of reading it from the profile page |
| `--windows-auth` | Log in to SQL Server with your Windows account |
| `--server`, `--database`, `--db-user`, `--password` | Database connection (see environment variables above) |
| `--delay SECONDS` | Pause between page requests (default 1) |
| `--dry-run` | Download and parse, but don't save |
| `--html-file FILE` | Parse a saved page instead of downloading (testing) |

`--incremental` assumes the archive is complete up to its newest post. If a full download was interrupted, finish it first (the script prints the resume command), otherwise the gap is never filled. Posts edited after they were saved are not refreshed.

## Table

```sql
CREATE TABLE dbo.posts (
    id        INT IDENTITY(1,1) PRIMARY KEY,
    username  NVARCHAR(100)  NOT NULL,
    userid    INT            NOT NULL,
    title     NVARCHAR(500)  NULL,
    link      NVARCHAR(450)  NOT NULL,   -- unique
    [time]    TIME(0)        NULL,
    [date]    DATE           NULL,       -- forum time as seen by a guest (UTC)
    category  NVARCHAR(300)  NULL,
    posthtml  NVARCHAR(MAX)  NULL,
    posttext  NVARCHAR(MAX)  NULL
);
```

## Be polite

This reads public pages as a guest at about one request per second. Keep the delay at 1 second or more so the forum isn't overloaded.

## License

[MIT](LICENSE)
