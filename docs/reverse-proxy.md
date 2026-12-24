# Reverse proxy + TLS

The app publishes on host port **8042** by default (`OIKONOME_PORT` in
`docker/.env`; the installer auto-picks the next free port if 8042 is
taken — adjust the examples to yours). Put a TLS proxy in front for
anything beyond your LAN. Session cookies are marked `Secure` only when
the request reached the app over HTTPS — directly, or through a trusted
proxy that says so (below) — so a plain-HTTP LAN install still signs in.
Or skip hand-rolling entirely: `./oikonome.sh https <domain>`
stands up a Caddy container for you (see the quickstart).

## Upload size and time limits

The app takes uploads up to 64 MB (receipts, statements, a folder of
files), and up to 512 MB on the restore door (`/api/import`, `/import`)
for an export ZIP. A tax document read by the AI can take up to 10
minutes before it answers. The proxy has to allow both, or the upload
fails at the proxy with its own `413` or `504` page before the app sees
it. Caddy has neither limit by default; nginx and Traefik need the
settings shown below.

## Caddy (easiest)
```
budget.example.com {
    reverse_proxy 127.0.0.1:8042
}
```
Caddy sets no body cap and no response timeout by default, so this is
enough. If you add a `request_body` limit, keep it at `max_size 512MB` or
more.

## nginx
```
server {
    listen 443 ssl;
    server_name budget.example.com;
    # ... your ssl_certificate lines ...
    # nginx caps request bodies at 1 MB and waits 60 s for a reply by
    # default; uploads need 512 MB (an export restore) and a tax document
    # read can take up to 10 minutes
    client_max_body_size 512m;
    proxy_read_timeout 600s;
    proxy_send_timeout 600s;
    location / {
        proxy_pass http://127.0.0.1:8042;
        proxy_set_header Host $host;
        proxy_set_header Origin $http_origin;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```
Forward `X-Forwarded-Proto: https` from your proxy **and** list the proxy's
address in `OIKONOME_TRUSTED_PROXIES` (below) — the app sends HSTS
(`Strict-Transport-Security`) and keeps cookies `Secure` only when a
*trusted* proxy says the request came in over HTTPS. From any other peer
the header is ignored, so a client can't forge it.

Keep the `Host`/`Origin` headers intact — cross-origin write protection
compares them.

If your proxy forwards only selected paths, include
`/.well-known/assetlinks.json` and `/.well-known/apple-app-site-association` — the Android and iOS apps' passkey sign-in
depends on those files being reachable on your domain.
The links in the daily email land on top-level paths, not under `/app` or
`/api`: `/act` (the *Needs you* buttons), `/unsubscribe` and
`/recipient-invite`. Forward those too, and `/metrics` if something
outside the LAN scrapes it.

An authentication layer in front of the whole site (basic auth, an SSO
gateway) breaks everything that signs in with a bearer token instead of a
browser: the mobile app and its home-screen widget, collector scripts, and
the integrations doors (`/api/integrations/*`, `/metrics`) that
Prometheus, Home Assistant and the MCP server use. Exempt those paths, or
keep such a layer to the admin console (below). A scraper refused by the
app gets a `401` with a JSON reason, never a redirect to the sign-in page.

## Real client IPs behind the proxy

Rate limiting and the sessions panel key on the connecting address, which
behind a proxy is the proxy itself — every visitor shares one rate-limit
bucket. Tell the app which addresses are your proxy by setting
`OIKONOME_TRUSTED_PROXIES` in `docker/.env` (comma-separated IPs or
CIDRs); requests from those addresses then use the `X-Forwarded-For`
chain to find the real client, and `X-Forwarded-Proto` /
`X-Forwarded-Host` to decide HSTS, `Secure` cookies, and the passkey
origin. Leave it empty when nothing proxies the app —
the forwarded headers are all ignored, so clients can't forge their
address, scheme, or host.

```
OIKONOME_TRUSTED_PROXIES=127.0.0.1,10.89.0.0/24
```

Which address the proxy arrives from depends on the runtime: a proxy on
the host reaches a Docker container from the gateway of the compose
project's network (`docker network inspect <project>_default -f
'{{(index .IPAM.Config 0).Gateway}}'` with `<project>` = `COMPOSE_PROJECT_NAME`
in `docker/.env`; usually a 172.16.0.0/12 or 192.168.0.0/16 address) and a
rootless Podman container from the pod network (10.89.x.x by default);
a proxy in another container arrives from that container's address.

The built-in proxy (`./oikonome.sh https <domain>`) sets this for you:
it trusts the container-network ranges (`10.88.0.0/15,172.16.0.0/12`)
Caddy connects from, and never overwrites a value you've set yourself. A
client that connects to the plain app port can arrive from those ranges
too (Docker relays IPv6 connections through the network's gateway) and
could then forge its address, so turning HTTPS on also binds that port to
this machine (`OIKONOME_BIND_ADDRESS=127.0.0.1`), unless you set an
address yourself. An instance that was already on HTTPS keeps its port
open and `status` says so. When the engine put the
compose network somewhere else (Docker moves on to 192.168.x.x once its
172.x ranges are used up), it adds that network's own range. If the
network is later recreated on another range, run the command again.

(With a containerized proxy like `./oikonome.sh https`, use the compose
network's subnet — `podman network inspect` shows it.)

### Behind Cloudflare (orange cloud)

If the domain is proxied by Cloudflare, the connecting address is a Cloudflare
edge address and the real visitor arrives in `Cf-Connecting-Ip` instead. Set

```
OIKONOME_BEHIND_CLOUDFLARE=1
```

in `docker/.env` and re-run `./oikonome.sh https <domain>`: the generated
Caddyfile then trusts Cloudflare's published edge ranges and reads the visitor
from that header, so rate limiting, the sessions panel, auto-ban and the
security log all see the real client. This is separate from
`OIKONOME_TRUSTED_PROXIES` above, and it is spoof-safe — a request arriving
straight at the origin (a peer outside the Cloudflare ranges) can only ever
attribute its own address. The edge ranges are baked into `oikonome.sh`;
refresh them from cloudflare.com/ips if Cloudflare changes the list.

**Spelling matters for on/off settings.** Every yes/no variable here —
`OIKONOME_BEHIND_CLOUDFLARE`, `OIKONOME_AUTOBAN`, `OIKONOME_AUTO_REBOOT` and
the rest — is read as a boolean: only `1`, `true`, `yes` or `on`
(case-insensitive) turn it on. `=0`, the most natural way to write "off", is
off, and so is anything else. Left unset or empty, each keeps its default
(auto-ban's is on). Both the app and `oikonome.sh` read them the
same way, so the generated proxy config and the running app never disagree.

### Auto-ban keys on the resolved client

Once `OIKONOME_TRUSTED_PROXIES` is set, the built-in **auto-ban** also keys on
the real client, so a bot hammering login/signup is short-blocked by its own
address rather than the proxy's (which would take out every visitor). Leave it
unset behind a proxy and rate limiting, auto-ban and the per-address share of
the upload slots all collapse to a single shared bucket — the one
misconfiguration to avoid, because one busy visitor then spends everyone's
budget.

### Rootless Podman hides client addresses

Under **rootless Podman** every published-port connection reaches the app
through a user-space forwarder, so the app sees its own pod-network address
(`10.88.x.x` / `10.89.x.x`, or the container's own address) as the client of
every request. Auto-ban, per-address rate limits and `OIKONOME_ADMIN_IPS` then
all act on that one address: bans never fire, and an `OIKONOME_ADMIN_IPS` set
to a LAN range locks everyone out of the console. `./oikonome.sh https`
binds the app port (8042) to this machine only. Where that port is still open
to the LAN with HTTPS on (an instance that was on HTTPS before `https` did
this, or an address you set yourself), its clients arrive from inside the
trusted container range, so a client that skips Caddy can forge
`X-Forwarded-For` / `X-Forwarded-Proto`.

`./oikonome.sh install`, `https` and `status` print a warning when they detect
rootless Podman, and the app logs `event=client_address_hidden` once when auto-ban
or `OIKONOME_ADMIN_IPS` is on and its first client looks like the pod network.
Either remedy fixes it:

- run the stack as root, or under Docker; or
- publish the app port on loopback only — set `OIKONOME_BIND_ADDRESS=127.0.0.1`
  in `docker/.env` and re-run `./oikonome.sh upgrade` — and front it with a
  reverse proxy on the host that sets `X-Forwarded-For` (and
  `X-Forwarded-Proto` if it terminates TLS).

  Listing the host proxy in `OIKONOME_TRUSTED_PROXIES` cannot work here:
  rootless Podman's port forwarder hands the app every host connection with
  the container's own address as the peer, never `127.0.0.1`. Instead, when
  the port is bound to loopback the app trusts the forwarded headers from
  its own addresses (the container's address and loopback), because only
  processes on the host can reach a loopback-only port. It logs
  `event=forwarder_trusted` with those addresses on the first request. On
  any other bind that trust is off — the same forwarder then carries LAN
  clients too, and they could forge the header. `OIKONOME_TRUSTED_PROXIES`
  is only needed in this layout if another proxy sits in front of the host
  one (a CDN, say): list that proxy's ranges so the walk steps past them.
  Any process on the host that calls the loopback port directly, without
  the header, is still seen as the container's own address, and the app
  logs `event=client_address_hidden` for it.

  Use the setting, not a compose override file: compose *merges* an
  override's `ports` list into the base one instead of replacing it, so
  `ports: ["127.0.0.1:8042:8080"]` there keeps the every-interface binding
  and the stack then fails to start with the port already in use. Under
  rootless Podman the installer writes a `docker/compose.override.yaml` of
  its own and refreshes it on each run; a file you wrote is kept as it is.
  Yours then has to give the `postgres` service the line the installer's
  would, `userns_mode: keep-id:uid=999,gid=999`, or the database files are
  no longer owned by you. The installer warns when it is missing.

## Abuse defense: auto-ban + fail2ban

A client IP that keeps failing login is **auto-banned** — rejected with `429`
before routing, cheaply, for 15 minutes (escalating for repeat offenders).
Tripping a rate limit is not itself a strike: the limit already refuses the
excess, and a crowd of phones behind one carrier address (CGNAT) trips it
honestly — and that holds for every limit, the upload budget included.
Only public IPs are eligible (loopback/LAN never), and it is
on by default (`OIKONOME_AUTOBAN=0` disables it).

An IPv6 client is counted as its whole **/64**, for the per-address limits,
the strikes and the ban alike: a /64 is what a provider hands one customer,
and a host that owns one can answer from any of its addresses, so counting
per address would let it step past every cap. IPv4 addresses are counted as
they are. The `ip=` in the log lines below is still the exact address.
One wider rule sits on top, for the sign-in human check only: after 15
failed sign-ins in 15 minutes from one IPv6 **/48**, every address in that
/48 is asked to prove it is human. That is a challenge and nothing more —
never a ban and never a strike — so a host rotating through the /64s of its
/48 cannot dodge the check, while an office or carrier pool sharing one is
at most shown a checkbox.

Every security event is also logged to **stdout** as one stable line for an
external jail:

```
oikonome-security event=auth_fail ip=203.0.113.7 route=login
oikonome-security event=ratelimited ip=203.0.113.7 route=signup
oikonome-security event=autoban ip=203.0.113.7 ban_seconds=900 prior_bans=1
oikonome-security event=passkey_refused ip=203.0.113.7 route=login_passkey kind=ValueError why=unknown_passkey
```

`ip=` is the **resolved** client (past the proxy / Cloudflare), so a host-side
`fail2ban` jail filtering on `oikonome-security event=autoban ip=<HOST>` bans the
actual offender at your firewall, not the proxy. (Filter on `event=autoban` — the
`auth_fail` lines are the individual strikes leading up to it; `ratelimited`
lines are logged for visibility and are not strikes.)

A `passkey_refused` line says why a passkey was turned away — the person is
only told it did not work. `why=unknown_passkey` is a key this server has
never stored. A `why=` that begins `Unexpected_client_data_origin` followed
by `android:apk-key-hash:…` is an Android build signed with a certificate
that is not in `OIKONOME_ANDROID_CERT_SHA256`: every person on that build is
refused until its fingerprint is added. An app store can sign with more than
one key over an app's life, and newer Android versions present the newest,
so list every key in the app's signing history, not only the first.
Point the jail at the app container's logs (`docker logs`/journald).

## Optional: Cloudflare Turnstile on the login page

Rate limits answer *how fast is this address knocking?* — which a credential-
stuffing run spread thinly across a botnet never trips. **Turnstile** answers a
different question, *is this a human?*, with a silent browser challenge that
only shows a checkbox when something looks off.

It is **off unless you configure it**, so a self-hosted instance loads no
third-party script and needs no Cloudflare account. To turn it on, create a
widget at dash.cloudflare.com → Turnstile (the free plan is ample — 20 widgets,
10 hostnames each, unlimited challenges) and set both keys in `.env`:

```
OIKONOME_TURNSTILE_SITE_KEY=0x4AAA…      # public, rendered in the page
OIKONOME_TURNSTILE_SECRET=0x4AAA…        # private, server-side only
```

The widget then appears on `/login` and `/signup`. Your domain does **not** need
to be on Cloudflare — Turnstile works standalone.

**Sign-in is only challenged when it looks risky.** Signing in with the right
password on the first try never has to pass the check; it arms once failed
attempts pile up against that IP address or that account, and a successful
sign-in clears it again. The reason is that a browser extension, a DNS filter
or a locked-down network can stop Cloudflare's script from ever rendering the
widget — leaving nothing to click — so an unconditional check turns those
setups into a lockout. Gated this way, that dead end can only be reached by
someone already failing to sign in, and a passkey still goes around it
entirely. **Signup is challenged every time**: it has no history to judge, and
a bot getting through costs a whole account.

One exception to the quiet path: if failed sign-ins spike across the whole
instance — a stuffing run from many addresses at many accounts, which no
single per-IP or per-account count would notice — every sign-in is challenged
until the burst subsides. That count measures breadth: a source (an IPv4
address, or an IPv6 /48) adds at most three failures to it, so arming it
takes failures from many sources and no single host can do it alone — it
would otherwise put a check in front of every sign-in, including the phone
apps, which cannot show one and send the person to the emailed unlock link.

If Cloudflare is unreachable the check **fails open** and sign-in still works.
That is deliberate: a third-party outage must not lock you out of your own
finances, and the other defenses (per-IP limits, per-account lockout, auto-ban)
are all still standing. A token Cloudflare actively *rejects* is refused.

## Optional: Cloudflare Access in front of the admin console

The operator console at `/admin/console` is the highest-value door on the box —
it can back up, restore, reset and uninstall the instance. If your domain is
already on Cloudflare, you can put an **Access** policy on `/admin*` so an
unauthenticated request never reaches the app at all.

An edge policy on its own is only as good as the secrecy of the origin
address, though: if
someone learns the server's IP address and asks it directly, the policy is not
in the path. So tell the app to check for itself. In Cloudflare's Zero Trust
dashboard, create a self-hosted application for `yourdomain.com/admin`, then
copy its **Application Audience (AUD) tag** and your team name into `.env`:

```
OIKONOME_CF_ACCESS_TEAM=yourteam           # or yourteam.cloudflareaccess.com
OIKONOME_CF_ACCESS_AUD=8f2a…               # the application's AUD tag
```

With both set, every console request must carry a valid, unexpired Access
assertion issued to *that* application, or it gets the same 404 a probe gets.
Nothing else on the instance is affected — this covers the console only.

Unlike Turnstile, this **fails closed**: if the assertion is missing, forged or
its signing keys cannot be fetched, the console is shut. That is the right trade
for a door onto host operations, but it means a Cloudflare problem locks *you*
out too. The way back in is to unset the two variables and apply it
(`cd docker && docker compose up -d` — a plain `restart` keeps the old
values); keep that in mind before enabling it on a box you can only reach through the console.

## Built-in proxy on busy ports (second instance, another proxy)

The built-in Caddy binds host **80/443** by default, so only one thing on
the machine can own them. If they're already taken — another web server,
or a second Oikonome instance's proxy — move this instance's proxy ports
in `docker/.env`:

```
OIKONOME_HTTP_PORT=8080
OIKONOME_HTTPS_PORT=8443
```

`./oikonome.sh https <domain>` checks the ports up front and warns with
these instructions when they're in use. Caveat: Let's Encrypt's
certificate challenges still arrive on 80/443, so with moved ports the
domain must be port-forwarded (80 → `OIKONOME_HTTP_PORT`, 443 →
`OIKONOME_HTTPS_PORT`) at your router or firewall — or put ONE host-level
proxy (nginx/Caddy, above) in front of all instances instead.

## Traefik (compose labels)
```yaml
labels:
  - traefik.http.routers.oikonome.rule=Host(`budget.example.com`)
  # 8080 is the port INSIDE the container (traefik talks to the container
  # directly, not the published host port)
  - traefik.http.services.oikonome.loadbalancer.server.port=8080
```
Traefik sets no body cap unless you add a `buffering` middleware (keep its
`maxRequestBodyBytes` at 536870912 or more). Its entrypoint read timeout
is 60 s by default in v3, which a large restore over a slow link can
outlast; raise it in the static configuration:
```yaml
entryPoints:
  websecure:
    transport:
      respondingTimeouts:
        readTimeout: 600s
```

## The "back in a moment" page

The generated Caddyfile serves a small self-refreshing page (status 503,
`Retry-After: 5`) whenever the app does not answer — during the restart a
deploy or a capacity change causes, or if the app has crashed. Monitors still
see a 503, so an outage is never hidden; people see a sentence instead of a
blank error. Only a GET gets the plain refresh. A form that was submitted
(a POST) gets a version that does not resubmit it: a refresh would re-request
the form's URL without its fields, and a one-time link would then read as
used. That version waits for `/readyz` and then goes back to the form, so the
person presses the button again. If you run your own proxy, copy the whole
`handle_errors 502 503 504` block, both `handle` branches, from a generated
Caddyfile.

A restart announced ahead of time (the admin console's reboot, or
`OIKONOME_AUTO_REBOOT`) is covered inside the app as well: a page already
open counts down, then shows its own restart page until the server answers,
whatever proxy is in front. The proxy's page is what a fresh load, or an
unannounced restart, sees.
