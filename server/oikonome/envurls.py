"""Connection URLs with their passwords kept beside them, not inside them.

compose.yaml hands the app and worker URLs that carry no password —
postgresql://oikonome_app@postgres:5432/oikonome, redis://redis:6379/0 —
and the passwords in variables of their own. A password pasted into a URL
as typed is read as part of the address when it holds '/', '@', '%', '#',
'?' or a space, so it is put in here instead, percent-encoded, which every
client decodes again.

A URL that already carries a password (an older compose file, a DSN set
by hand, a test database, an empty one meaning "no AUTH") is returned
exactly as given, so nothing that worked before changes.
"""

import os
from urllib.parse import quote, unquote, urlsplit

# The database roles compose names in its password-free URLs, and the
# variable holding each one's password. Any other user — the migrate
# service's superuser, a provider's admin — signs in through PGPASSWORD,
# so its URL is never given a password here.
ROLE_PASSWORD_ENV = {
    "oikonome_app": "OIKONOME_APP_PASSWORD",
    "oikonome_admin": "OIKONOME_ADMIN_PASSWORD",
}


def with_password(url: str, password: str | None) -> str:
    """`url` with `password` put into it, percent-encoded, when it holds
    none; unchanged when it already holds one or when there is no
    password to add."""
    if not password or "://" not in url:
        return url
    parts = urlsplit(url)
    if parts.password is not None:
        return url
    userinfo, _, hostport = parts.netloc.rpartition("@")
    netloc = f"{userinfo}:{quote(password, safe='')}@{hostport}"
    start = len(parts.scheme) + 3            # past "<scheme>://"
    return url[:start] + netloc + url[start + len(parts.netloc):]


def add_role_password(dsn: str) -> str:
    """`dsn` signed in as its role: the password of an app role named in
    ROLE_PASSWORD_ENV is added when the DSN carries none. Takes a URL or
    a libpq keyword string."""
    if not dsn:
        return dsn
    if "://" in dsn:
        user = urlsplit(dsn).username
        user = unquote(user) if user else None
    else:
        from psycopg.conninfo import conninfo_to_dict
        params = conninfo_to_dict(dsn)
        if "password" in params:
            return dsn
        user = params.get("user")
    env = ROLE_PASSWORD_ENV.get(user or "")
    password = os.environ.get(env) if env else None
    if not password:
        return dsn
    if "://" in dsn:
        return with_password(dsn, password)
    from psycopg.conninfo import make_conninfo
    return make_conninfo(dsn, password=password)


def postgres_dsn(var: str, default: str) -> str:
    """The DSN in environment variable `var` (else `default`), with its
    role's password added."""
    return add_role_password(os.environ.get(var, default))


def redis_url(default: str = "redis://localhost:6379/0") -> str:
    """REDIS_URL (else `default`) with REDIS_PASSWORD added. An empty
    result stays empty: some readers take that as "no shared store"."""
    return with_password(os.environ.get("REDIS_URL", default),
                         os.environ.get("REDIS_PASSWORD"))
