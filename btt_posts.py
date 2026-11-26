#!/usr/bin/env python3
r"""
Download a bitcointalk.org user's posts (profile -> Show posts) into SQL Server.

Usage (VS Code terminal):
    .venv\Scripts\python -m pip install -r requirements.txt     (once; then run with .venv\Scripts\python or activate the venv)
    set BTT_DB_PASSWORD=yourpassword          (PowerShell: $env:BTT_DB_PASSWORD="yourpassword")
    py btt_posts.py --profile "https://bitcointalk.org/index.php?action=profile;u=976210"
    py btt_posts.py --profile "https://bitcointalk.org/index.php?action=profile;u=976210" --start-page 1 --end-page 5
    py btt_posts.py --profile "https://bitcointalk.org/index.php?action=profile;u=976210" --incremental   (quick update: stop at first page with no new posts)
    py btt_posts.py --profile "https://bitcointalk.org/index.php?action=profile;u=976210" --windows-auth  (Windows login instead of a SQL password)
    py btt_posts.py --profile 976210 --username nullius --html-file post.html --dry-run   (offline parser test)

The user id comes from the link (u=...); the user name is read from "Name:" on the profile page
and you are asked to confirm it before anything is downloaded (--yes skips the question).
At the end the full command for the next (incremental) run is printed.
Quote the link: in PowerShell an unquoted ';' ends the command.

Page N of the post list is  ...;sa=showPosts;start=(N-1)*20
Re-running is safe: posts already in the table (same link) are skipped.
"""
import argparse, datetime as dt, getpass, os, re, sys, time
import requests
from bs4 import BeautifulSoup

PROFILE = 'https://bitcointalk.org/index.php?action=profile;u={uid}'
BASE = PROFILE + ';sa=showPosts'
PER_PAGE = 20
HEADERS = {'User-Agent': 'Mozilla/5.0 (personal archive script; low rate)'}

# Database defaults: set these once as environment variables instead of passing them every run.
DEFAULT_SERVER = os.environ.get('BTT_DB_SERVER', r'localhost\SQLEXPRESS')
DEFAULT_DB = os.environ.get('BTT_DB_NAME', 'bitcointalk')
DEFAULT_USER = os.environ.get('BTT_DB_USER', '')

DATE_FORMATS = ['%B %d, %Y, %I:%M:%S %p']   # October 19, 2020, 09:29:24 AM


# ---------------------------------------------------------------- fetching
def fetch(session, url, retries=5, delay=2.0):
    for attempt in range(1, retries + 1):
        try:
            r = session.get(url, headers=HEADERS, timeout=30)
            if r.status_code == 200:
                return r.content
            print(f'  HTTP {r.status_code} on {url} (attempt {attempt})')
        except requests.RequestException as e:
            print(f'  {e.__class__.__name__} on {url} (attempt {attempt})')
        if attempt < retries:
            time.sleep(max(delay, 1.0) * 2 ** attempt)   # back off: 2s, 4s, 8s, 16s (at --delay 1)
    raise RuntimeError(f'giving up on {url}')


def parse_userid(profile):
    """'https://bitcointalk.org/index.php?action=profile;u=976210' (or just '976210') -> 976210."""
    s = profile.strip()
    if s.isdigit():
        return int(s)
    m = re.search(r'[?;&]u=(\d+)', s)
    if not m:
        sys.exit(f'Could not find a user id (u=...) in {profile!r}.\n'
                 f'Expected a link like https://bitcointalk.org/index.php?action=profile;u=976210\n'
                 f'Put the link in quotes: in PowerShell the ";" otherwise cuts it off.')
    return int(m.group(1))


def parse_profile_name(html):
    """The 'Name:' value from the profile summary table, or None if it isn't there."""
    soup = BeautifulSoup(decode(html), 'html.parser')
    for b in soup.select('td > b'):
        if b.get_text(strip=True).rstrip(':').strip().lower() == 'name':
            value = b.parent.find_next_sibling('td')
            name = value.get_text(strip=True) if value else ''
            if name:
                return name
    return None


def get_profile_name(session, uid, a, tries=4):
    url = PROFILE.format(uid=uid)
    for attempt in range(1, tries + 1):
        name = parse_profile_name(fetch(session, url, delay=a.delay))
        if name:
            return name
        print(f'  no "Name:" on the profile page (attempt {attempt}/{tries})')
        if attempt < tries:
            print(f'  retrying in {10 * attempt}s')
            time.sleep(10 * attempt)
    sys.exit(f'Could not read the user name from {url} (forum busy, or no such user?). '
             f'You can pass it yourself with --username.')


def page_url(uid, page):
    url = BASE.format(uid=uid)
    return url if page == 1 else f'{url};start={(page - 1) * PER_PAGE}'


def page_nav(soup):
    """The 'Pages:' navigation cell. Present on every real showPosts page (even an empty one),
    missing on busy / rate-limit / error pages that still come back as HTTP 200."""
    return soup.select_one('#bodyarea tr.catbg3 td')


def get_page(session, url, a, username, userid, tries=4):
    """Fetch + parse one list page. A page with no posts AND no 'Pages:' nav is not a real
    post list (forum busy, rate limited, ...): wait and retry, then give up."""
    for attempt in range(1, tries + 1):
        soup, posts = parse_posts(fetch(session, url, delay=a.delay), username, userid)
        if posts or page_nav(soup) is not None:
            return soup, posts
        title = soup.title.get_text(strip=True) if soup.title else '?'
        print(f'  no posts and no page navigation (page title: {title!r}) (attempt {attempt}/{tries})')
        if attempt < tries:
            print(f'  retrying in {10 * attempt}s')
            time.sleep(10 * attempt)
    raise RuntimeError(f'{url} did not return a post list after {tries} attempts')


def last_page(soup):
    """Highest page number from the 'Pages:' navigation row (tr.catbg3)."""
    starts = [0]
    nav = page_nav(soup)
    if nav is None:
        raise RuntimeError('no "Pages:" navigation found; cannot tell how many pages there are')
    for a in nav.select('a.navPages[href]'):
        m = re.search(r';start=(\d+)', a['href'])
        if m:
            starts.append(int(m.group(1)))
    return max(starts) // PER_PAGE + 1


# ---------------------------------------------------------------- parsing
def parse_when(raw, now=None):
    """'on: <b>Today</b> at 10:31:08 PM' or 'October 19, 2020, 09:29:24 AM' -> (date, time).
    'Today'/'Yesterday' are resolved against the forum clock as seen by a guest (UTC)."""
    now = now or dt.datetime.now(dt.timezone.utc)
    s = re.sub(r'^\s*on:\s*', '', raw).strip()
    m = re.match(r'(Today|Yesterday)\s+at\s+(.+)$', s, re.I)
    if m:
        t = dt.datetime.strptime(m.group(2).strip(), '%I:%M:%S %p').time()
        d = now.date() - dt.timedelta(days=1 if m.group(1).lower() == 'yesterday' else 0)
        return d, t
    for f in DATE_FORMATS:
        try:
            x = dt.datetime.strptime(s, f)
            return x.date(), x.time()
        except ValueError:
            pass
    return None, None


def html_to_text(div):
    soup = BeautifulSoup(str(div), 'html.parser')
    for br in soup.find_all('br'):
        br.replace_with('\n')
    for tag in soup.select('div.quoteheader, div.codeheader'):
        tag.insert_after('\n')
    for tag in soup.select('div.quote, div.code, li, hr'):
        tag.insert_before('\n'); tag.insert_after('\n')
    text = soup.get_text()
    text = text.replace('\xa0', ' ')
    text = re.sub(r'[ \t]+\n', '\n', text)
    return re.sub(r'\n{3,}', '\n\n', text).strip()


def decode(raw):
    """Page claims ISO-8859-1 but often carries UTF-8 bytes; try UTF-8 strictly first."""
    if isinstance(raw, str):
        return raw
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError:
        return raw.decode('cp1252', errors='replace')


def parse_posts(html, username, userid):
    soup = BeautifulSoup(decode(html), 'html.parser')
    posts = []
    for head in soup.select('tr.titlebg2'):
        cells = head.find_all('td', recursive=False)
        if len(cells) != 3 or 'middletext' not in (cells[1].get('class') or []):
            continue                                  # profile header rows etc.
        links = cells[1].find_all('a')
        if not links:
            continue
        title_a = links[-1]
        category = ' / '.join(a.get_text(strip=True) for a in links[:-1])
        d, t = parse_when(cells[2].get_text(' ', strip=True))
        body_table = head.find_parent('table').find_next_sibling('table')
        post_div = body_table.select_one('div.post') if body_table else None
        if post_div is None:
            continue
        posts.append(dict(
            username=username, userid=userid,
            title=title_a.get_text(strip=True), link=title_a['href'],
            date=d, time=t, category=category,
            posthtml=post_div.decode_contents(), posttext=html_to_text(post_div),
        ))
    return soup, posts


# ---------------------------------------------------------------- database
DDL = """
IF OBJECT_ID('dbo.posts', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.posts (
        id        INT IDENTITY(1,1) PRIMARY KEY,
        username  NVARCHAR(100)  NOT NULL,
        userid    INT            NOT NULL,
        title     NVARCHAR(500)  NULL,
        link      NVARCHAR(450)  NOT NULL,
        [time]    TIME(0)        NULL,
        [date]    DATE           NULL,
        category  NVARCHAR(300)  NULL,
        posthtml  NVARCHAR(MAX)  NULL,
        posttext  NVARCHAR(MAX)  NULL
    );
    CREATE UNIQUE INDEX UX_posts_link ON dbo.posts(link);
END
"""

INSERT = """
INSERT INTO dbo.posts (username, userid, title, link, [time], [date], category, posthtml, posttext)
SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?
WHERE NOT EXISTS (SELECT 1 FROM dbo.posts WHERE link = ?)
"""


def connect(a):
    import pyodbc
    drivers = [d for d in pyodbc.drivers() if 'SQL Server' in d]
    if not drivers:
        sys.exit('No SQL Server ODBC driver found. Install "ODBC Driver 18 for SQL Server".')
    driver = next((d for d in drivers if 'ODBC Driver 18' in d), None) or \
             next((d for d in drivers if 'ODBC Driver 17' in d), drivers[0])
    cs = (f'DRIVER={{{driver}}};SERVER={odbc_value(a.server)};DATABASE={odbc_value(a.database)};'
          f'TrustServerCertificate=yes;')
    if a.windows_auth:
        cs += 'Trusted_Connection=yes;'
        who = 'Windows login'
    else:
        if not a.db_user:
            sys.exit('No SQL Server login given: use --db-user (or set BTT_DB_USER), '
                     'or --windows-auth to log in with your Windows account.')
        pwd = a.password or os.environ.get('BTT_DB_PASSWORD') or getpass.getpass(f'Password for {a.db_user}: ')
        cs += f'UID={odbc_value(a.db_user)};PWD={odbc_value(pwd)};'
        who = a.db_user
    conn = pyodbc.connect(cs, autocommit=False)
    print(f'Connected to {a.server}/{a.database} as {who} via "{driver}"')
    return conn


def odbc_value(v):
    """Brace-quote a connection-string value so ';', '=', '{', '}' etc. can't break it."""
    return '{' + str(v).replace('}', '}}') + '}'


def save(conn, posts):
    cur = conn.cursor()
    new = 0
    for p in posts:
        cur.execute(INSERT, p['username'], p['userid'], p['title'], p['link'], p['time'], p['date'],
                    p['category'], p['posthtml'], p['posttext'], p['link'])
        new += cur.rowcount
    conn.commit()
    return new


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description='Archive a bitcointalk user\'s posts into SQL Server')
    ap.add_argument('--profile',
                    help='profile link in quotes, e.g. "https://bitcointalk.org/index.php?action=profile;u=976210", '
                         'or just the number')
    ap.add_argument('profile_pos', nargs='?', help=argparse.SUPPRESS)   # same, without --profile
    ap.add_argument('--userid', type=int, help='instead of the profile link')
    ap.add_argument('--username', help='skip reading the name from the profile page (and the confirmation)')
    ap.add_argument('--yes', action='store_true',
                    help='accept the name read from the profile page without asking (for scheduled runs)')
    ap.add_argument('--start-page', type=int, default=1)
    ap.add_argument('--end-page', type=int, default=0, help='0 = last page')
    ap.add_argument('--delay', type=float, default=1.0, help='seconds between page requests')
    ap.add_argument('--server', default=DEFAULT_SERVER, help='default: BTT_DB_SERVER or localhost\\SQLEXPRESS')
    ap.add_argument('--database', default=DEFAULT_DB, help='default: BTT_DB_NAME or bitcointalk')
    ap.add_argument('--db-user', default=DEFAULT_USER, help='default: BTT_DB_USER')
    ap.add_argument('--password', help='or set BTT_DB_PASSWORD, or you will be prompted')
    ap.add_argument('--windows-auth', action='store_true',
                    help='log in to SQL Server with your Windows account (no db user/password)')
    ap.add_argument('--incremental', action='store_true',
                    help='start at the newest post and stop at the first page that contains a post already '
                         'in the database (quick update of a complete archive)')
    ap.add_argument('--dry-run', action='store_true', help='parse and print, do not touch the DB')
    ap.add_argument('--html-file', help='parse a saved page instead of downloading (testing)')
    a = ap.parse_args()

    s = requests.Session()
    if a.profile and a.profile_pos:
        ap.error('give the profile link once (with --profile)')
    a.profile = a.profile or a.profile_pos
    if a.profile:
        uid = parse_userid(a.profile)
        if a.userid and a.userid != uid:
            ap.error(f'--userid {a.userid} does not match the profile link (u={uid})')
        a.userid = uid
    if not a.userid:
        ap.error('give a profile link, e.g.\n  ' + command(a, uid=976210))
    if not a.username:
        a.username = a.profile_name = get_profile_name(s, a.userid, a)
        if not a.yes:
            a.username = confirm_username(a.username, a.userid)
    print(f'user: {a.username} (u={a.userid})')
    paging = ([f'--start-page {a.start_page}'] if a.start_page != 1 else []) + \
             ([f'--end-page {a.end_page}'] if a.end_page else [])
    print(f'running: {command(a, *paging, incremental=a.incremental, dry_run=a.dry_run)}')

    if a.html_file:
        _, posts = parse_posts(open(a.html_file, 'rb').read(), a.username, a.userid)
        for p in posts:
            print(f"{p['date']} {p['time']} | {p['category']} | {p['title']} | {p['link']}")
        print(f'{len(posts)} posts parsed')
        if a.dry_run:
            print('\n--- first post text ---\n' + (posts[0]['posttext'][:1500] if posts else ''))
            return
        conn = connect(a); conn.cursor().execute(DDL); conn.commit()
        print(f'{save(conn, posts)} new rows'); return

    conn = None
    if not a.dry_run:
        conn = connect(a)
        conn.cursor().execute(DDL); conn.commit()

    if a.incremental and not conn:
        print('note: --incremental has no effect with --dry-run (nothing is saved, so nothing is "new")')

    time.sleep(a.delay)                       # profile lookup just hit the forum
    page = a.start_page
    end = a.end_page
    total_new = total_seen = 0
    while True:
        url = page_url(a.userid, page)
        try:
            soup, posts = get_page(s, url, a, a.username, a.userid)
            if not end:
                end = last_page(soup)
                print(f'{a.username}: {end} pages in total')
        except RuntimeError as e:
            resume = [f'--start-page {page}'] + ([f'--end-page {end}'] if end else [])
            sys.exit(f'ERROR on page {page}: {e}\n'
                     f'{total_seen} posts read, {total_new} inserted so far (already committed).\n'
                     f'Resume with:\n  {command(a, *resume, dry_run=a.dry_run)}')
        new = save(conn, posts) if conn else 0
        total_new += new; total_seen += len(posts)
        print(f'page {page}/{end}: {len(posts)} posts, {new} new')
        if not posts:
            # A real (navigable) page with nothing on it: the list got shorter during the run.
            print('  empty page with valid navigation: reached the end of the list')
            break
        if a.incremental and conn and new < len(posts):
            # Newest first: once a page holds a post we already have, everything after it is older.
            print('  reached posts already in the database: archive is up to date (--incremental)')
            break
        if page >= end:
            break
        page += 1
        time.sleep(a.delay)
    print(f'done: {total_seen} posts read, {total_new} inserted')
    if a.dry_run:
        print(f'\nDry run only, nothing saved. To download everything into the database, run:\n  {command(a)}')
    else:
        print(f'\nNext time, to fetch only new posts, run:\n  {command(a, incremental=True)}')


def command(a, *extra, uid=None, incremental=False, dry_run=False):
    """The full command line for this user and DB settings (never includes the password)."""
    parts = [python_cmd(), os.path.basename(sys.argv[0]) or 'btt_posts.py',
             f'--profile "{PROFILE.format(uid=uid or a.userid)}"']
    if a.username and a.username != getattr(a, 'profile_name', None):
        parts.append(f'--username "{a.username}"')   # typed/corrected by hand: keep it
    if a.server != DEFAULT_SERVER:    parts.append(f'--server "{a.server}"')
    if a.database != DEFAULT_DB:      parts.append(f'--database "{a.database}"')
    if a.windows_auth:                parts.append('--windows-auth')
    elif a.db_user != DEFAULT_USER:   parts.append(f'--db-user "{a.db_user}"')
    parts += extra
    if incremental: parts.append('--incremental')
    if dry_run:     parts.append('--dry-run')
    return ' '.join(parts)


def python_cmd():
    """How to call the Python that is running now: '.venv\\Scripts\\python' inside a venv, else 'py'."""
    if sys.prefix == sys.base_prefix:
        return 'py'
    try:
        rel = os.path.relpath(sys.executable)
    except ValueError:                        # different drive
        return f'"{sys.executable}"'
    exe = os.path.splitext(rel)[0]
    return exe if not exe.startswith('..') else f'"{sys.executable}"'


def confirm_username(name, uid):
    """Ask the user to confirm the name read from the profile page; allow typing the right one."""
    no_prompt = (f'\nRead user name "{name}" (u={uid}) but cannot ask for confirmation here. '
                 f'Add --yes to accept it, or --username to set it.')
    if not sys.stdin.isatty():
        sys.exit(no_prompt)
    try:
        while True:
            ans = input(f'Profile u={uid} is "{name}". Is this the right user name? [y/n]: ').strip().lower()
            if ans in ('y', 'yes'):
                return name
            if ans in ('n', 'no'):
                new = input('Type the correct user name (or press Enter to cancel): ').strip()
                if not new:
                    sys.exit('Cancelled; nothing was downloaded.')
                return new
            print('  please answer y or n')
    except (EOFError, KeyboardInterrupt):
        sys.exit(no_prompt)


if __name__ == '__main__':
    main()
