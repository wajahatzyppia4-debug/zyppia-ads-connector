"""Zyppia SEO, phase 2: changing WordPress sites safely.

Each site runs the small Zyppia SEO Helper plugin (wordpress/zyppia-seo-helper) and is connected with one click:
wp_connect_site gives a link to the plugin's Approve page, which makes an Application Password for the person who
approves and sends it straight to this server (/wp/connect). The logins are kept in a Secret Manager secret
(WP_SECRET); WP_SITES / scripts/wp-site.sh still work for adding a site by hand. The plugin writes SEO
fields into Yoast SEO or Rank Math (or stores and prints them itself), and backs up a page's content before every
edit so it can be put back.

Like every Zyppia change: a tool only previews, apply_change makes it, and undo_change previews reversing it
(7 days). Content edits are re-checked at apply time: if the page was edited since the preview, nothing changes.
New posts and pages are always created as drafts.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Annotated, Any, Literal
from urllib.parse import urlencode, urlparse

import anyio
import httpx
from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .ads import AdsError
from .config import Settings, wp_sites
from .google_apis import fill
from .research import check_url
from .wp_store import SecretStore, StoreError
from .writes import PREVIEW, Change, PartialChange, Writer

def web_url(url: str) -> str:
    """Check an address's form only (no network call): it goes into page HTML, not to our server."""
    u = urlparse(url.strip())
    if u.scheme not in ("http", "https") or not u.hostname or " " in url.strip():
        raise AdsError(f"'{url}' isn't a full web address; it must start with https://")
    return url.strip()


READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
HELPER = "zyppia-seo/v1"
PLUGIN_ZIP = ("https://github.com/wajahatzyppia4-debug/zyppia-ads-connector/raw/main/wordpress/"
              "zyppia-seo-helper.zip")
SEO_FIELDS = ("seo_title", "meta_description", "focus_keyword", "canonical", "noindex")
LABELS = {"seo_title": "SEO title", "meta_description": "meta description", "focus_keyword": "focus keyword",
          "canonical": "canonical", "noindex": "noindex", "schema": "schema (JSON-LD)"}
MAX_CONTENT = 1_500_000
CONNECT_PAGE = "wp-admin/tools.php?page=zyppia-seo-connect"
CONNECT_TTL = 2 * 60 * 60
REFRESH_EVERY = 60
NOT_CONNECTED = "Connect it with wp_connect_site (one click in WordPress)."


def _host(value: str) -> str:
    v = value.strip()
    if "://" not in v:
        v = "https://" + v
    return (urlparse(v).hostname or "").lower().removeprefix("www.")


TERM_KINDS = {"product_cat": "WooCommerce category", "product_tag": "WooCommerce tag", "category": "category",
              "post_tag": "tag"}


def _where(page: dict[str, Any]) -> str:
    if page.get("kind") == "term":
        kind = TERM_KINDS.get(str(page.get("type")), f"'{page.get('type')}' term")
        return f"{kind} page: {page.get('link')} (id {page.get('id')})"
    return f"page: {page.get('link')} (id {page.get('id')})"


def _field_label(page: dict[str, Any]) -> str:
    f = page.get("content_field") or "content"
    if page.get("kind") != "term":
        return "content"
    return "description" if f == "description" else f"'{f}' text"


def _md5(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()  # noqa: S324 - a change check, not security


def _short(value: Any, n: int = 90) -> str:
    s = "" if value is None or value == "" else str(value)
    if not s:
        return "(empty)"
    return f"'{s[:n]}…'" if len(s) > n else f"'{s}'"


def _context(text: str, start: int, end: int, pad: int = 60) -> str:
    snippet = re.sub(r"<[^>]+>", "", text[max(0, start - pad):end + pad])
    return " ".join(snippet.split())


def _serialise(sites: dict[str, tuple[str, str, str]]) -> str:
    lines = ["# Zyppia SEO WordPress sites: address, login, application password (one per line)"]
    lines += [f"{b} {u} {p}" for b, u, p in (sites[h] for h in sorted(sites))]
    return "\n".join(lines) + "\n"


class WordPress:
    def __init__(self, settings: Settings, store: SecretStore | None = None, http=None):
        self.sites = dict(settings.wp_sites)
        secret = getattr(settings, "wp_secret", None)
        self.store = store or (SecretStore(secret) if secret else None)
        self.http = http or httpx.request
        self._loaded = 0.0

    # ------------------------------------------------------------- the list of sites

    def refresh(self, force: bool = False) -> None:
        """Re-read the saved sites (another server instance may have connected one)."""
        if not self.store or (not force and time.time() - self._loaded < REFRESH_EVERY):
            return
        try:
            self.sites = {**self.sites, **wp_sites(self.store.load())}
            self._loaded = time.time()
        except (StoreError, RuntimeError, KeyError, ValueError):
            pass  # keep what we have; saving reports problems clearly

    def save_site(self, base: str, login: str, password: str) -> str:
        if not self.store:
            raise AdsError("This server can't save WordPress sites yet. Run 'bash seo.sh' once in Cloud Shell.")
        host = _host(base)
        try:
            current = wp_sites(self.store.load())
        except StoreError as e:
            raise AdsError(str(e)) from None
        current[host] = (base, login, password)
        try:
            self.store.save(_serialise(current))
        except StoreError as e:
            raise AdsError(str(e)) from None
        self.sites = {**self.sites, **current}
        self._loaded = time.time()
        return host

    # ------------------------------------------------------------- one-click connect

    def connect_link(self, ref: str, user: str, sealer, public_url: str) -> dict[str, Any]:
        base = ref.strip()
        if "://" not in base:
            base = "https://" + base
        u = urlparse(base)
        if u.scheme != "https" or not u.hostname or "." not in u.hostname:
            raise AdsError("Give the site's https address, e.g. https://example.com")
        base = f"https://{u.netloc}"
        state = sealer.seal("wpc", {"h": _host(base), "u": user}, ttl=CONNECT_TTL)
        link = f"{base}/{CONNECT_PAGE}&" + urlencode({"connector": public_url, "state": state})
        self.refresh(force=True)
        out: dict[str, Any] = {
            "site": base, "connect_link": link, "link_expires_in": "2 hours",
            "steps": [
                "Make sure the Zyppia SEO Helper plugin (version 1.1 or later) is active on the site.",
                "Open the link while logged in to WordPress as an Editor or Administrator.",
                "Check the site and the Zyppia SEO address, then click Approve. Nothing else is needed.",
            ],
            "plugin_zip": PLUGIN_ZIP,
        }
        if _host(base) in self.sites:
            out["note"] = "This site is already connected; approving again replaces its login."
        return out

    def connect(self, body: dict[str, Any], sealer) -> tuple[int, dict[str, Any]]:
        """The plugin's POST to /wp/connect: check the link, check the login works, save it."""
        state = sealer.unseal("wpc", str(body.get("state") or ""))
        if not state:
            return 400, {"ok": False, "message": "This connect link has expired or isn't valid. Ask Claude for a new one."}
        site_url = str(body.get("site_url") or "").strip().rstrip("/")
        login, password = str(body.get("login") or "").strip(), str(body.get("password") or "").strip()
        if not site_url.startswith("https://") or not login or not password or len(login.split()) != 1:
            return 400, {"ok": False, "message": "The site sent an incomplete login. Update the Zyppia SEO Helper plugin."}
        if _host(site_url) != state["h"]:
            return 400, {"ok": False, "message": f"This link was made for {state['h']}, not {_host(site_url)}."}
        password = "".join(password.split())
        verified = True
        try:
            r = self.http("GET", f"{site_url}/wp-json/{HELPER}/status", auth=(login, password), timeout=20,
                          headers={"User-Agent": "ZyppiaSEOConnector/1.0"}, follow_redirects=False)
            if r.status_code in (401, 403):
                return 400, {"ok": False, "message": (
                    "Zyppia SEO couldn't sign in with the new Application Password. A security plugin or the host "
                    "may block Application Passwords or the REST API.")}
            verified = r.status_code == 200
        except httpx.HTTPError:
            verified = False  # some hosts can't take a second request while this one waits; the login is still fine
        try:
            host = self.save_site(site_url, login, password)
        except AdsError as e:
            return 500, {"ok": False, "message": str(e)}
        msg = "Connected. Go back to Claude and ask: \"List my WordPress sites\"."
        return 200, {"ok": True, "site": host, "verified": verified, "connected_by": state.get("u"), "message": msg}

    # ------------------------------------------------------------- talking to a site

    def site(self, ref: str) -> str:
        """The saved key (host) for a site address, a page address on it, or the host."""
        host = _host(ref)
        if host not in self.sites:
            self.refresh(force=True)
        if not self.sites:
            raise AdsError(f"No WordPress sites are connected yet. {NOT_CONNECTED}")
        if host in self.sites:
            return host
        raise AdsError(f"{host or ref} isn't a connected WordPress site. Connected: {', '.join(sorted(self.sites))}. "
                       f"{NOT_CONNECTED}")

    def call(self, host: str, method: str, path: str, params: dict[str, Any] | None = None,
             body: dict[str, Any] | None = None) -> Any:
        base, user, password = self.sites[host]
        url = check_url(f"{base}/wp-json/{path.lstrip('/')}")
        try:
            r = httpx.request(method, url, params=params, json=body, auth=(user, password), timeout=60,
                              headers={"User-Agent": "ZyppiaSEOConnector/1.0"}, follow_redirects=False)
        except httpx.HTTPError as e:
            raise AdsError(f"{base} didn't answer ({type(e).__name__}). Is the site up?") from None
        if r.status_code in (301, 302, 307, 308):
            raise AdsError(f"{base} redirects its API to {r.headers.get('location')}. Update the site's address in "
                           "connect the final https address again (wp_connect_site).")
        if r.status_code >= 400:
            try:
                err = r.json()
                code, msg = err.get("code", ""), err.get("message") or r.text[:200]
            except ValueError:
                code, msg = "", r.text[:200]
            raise AdsError(self.explain(base, r.status_code, code, msg, path))
        try:
            return r.json() if r.content else {}
        except ValueError:
            raise AdsError(f"{base} didn't answer with data (a security plugin or firewall may be blocking the "
                           "WordPress API).") from None

    @staticmethod
    def explain(base: str, status: int, code: str, msg: str, path: str) -> str:
        if status == 401 or code in ("rest_not_logged_in", "incorrect_password", "invalid_username"):
            return (f"{base} refused the login: {msg} The Application Password may have been revoked: connect "
                    "the site again (wp_connect_site), and check a security plugin isn't blocking Application Passwords.")
        if status == 404 and path.startswith(HELPER) and code == "rest_no_route":
            return (f"The Zyppia SEO Helper plugin isn't active on {base}. Install it (Plugins > Add New > Upload "
                    f"Plugin, file from {PLUGIN_ZIP}), activate it, then try again.")
        if status == 403:
            return f"{base}: {msg} The WordPress user needs the Editor or Administrator role."
        if status == 409:
            return f"{msg}"
        return f"{base} error ({status}): {msg}"

    def status(self, host: str) -> dict[str, Any]:
        base = self.sites[host][0]
        try:
            st = self.call(host, "GET", f"{HELPER}/status")
            return {"site": base, "ok": True, **st}
        except AdsError as e:
            return {"site": base, "ok": False, "problem": str(e)}

    def page(self, host: str, url: str | None = None, post_id: int | str | None = None,
             content: bool = False, field: str | None = None) -> dict[str, Any]:
        """A post, page or taxonomy term (WooCommerce category, category, tag). Terms have ids "term:<tax>:<id>"."""
        params: dict[str, Any] = {"content": 1} if content else {}
        if post_id:
            params["id"] = post_id
        else:
            params["url"] = url
        if field:
            params["field"] = field
        page = self.call(host, "GET", f"{HELPER}/resolve", params=params)
        if field and page.get("content_field") and page["content_field"] != field:
            fields = page.get("content_fields") or []
            raise AdsError(f"'{page.get('title')}' has no editable text field '{field}'. Fields: {', '.join(fields)}."
                           if fields else f"'{page.get('title')}' has no editable text field '{field}'.")
        return page

    # ------------------------------------------------------------- running a sealed change

    def execute(self, grt: str, steps: list[dict[str, Any]], ctx: dict[str, Any]):
        results: list[str] = []
        undo: list[dict[str, Any]] = []
        notes: set[str] = set()
        for i, raw in enumerate(steps):
            st = fill(raw, ctx)
            try:
                result, back = self._run(st)
            except AdsError as e:
                raise PartialChange(f"WordPress step {i + 1} ({raw.get('d')}) failed: {e}", results,
                                    list(reversed(undo)), notes) from None
            if st.get("s"):
                ctx[st["s"]] = result.get("id")
            results.append(f"WordPress: {st['d']}")
            if back:
                undo.append(back)
            elif st.get("n"):
                notes.add(st["n"])
        return results, list(reversed(undo)), notes

    def _run(self, st: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
        host, kind, b = st["h"], st["k"], st.get("b") or {}
        base = {"a": "wp", "h": host}
        if kind == "seo":
            r = self.call(host, "POST", f"{HELPER}/seo", body=b)
            prev = {k: v for k, v in (r.get("previous") or {}).items()}
            return r, {**base, "k": "seo", "d": f"put back the earlier SEO fields on {r['id']}",
                       "b": {"id": r["id"], **prev}}
        if kind == "edit":
            page = self.page(host, post_id=b["id"], content=True, field=b.get("field"))
            text = page.get("content") or ""
            if _md5(text) != b["expect_md5"]:
                raise AdsError("The page was edited since the preview, so nothing was changed. Preview it again.")
            new = apply_edits(text, b.get("edits") or [], b.get("prepend"), b.get("append"))
            r = self.call(host, "POST", f"{HELPER}/content",
                          body={"id": page["id"], "content": new, "expect_md5": b["expect_md5"],
                                **({"field": b["field"]} if b.get("field") else {})})
            return r, {**base, "k": "restore", "d": f"put back the content of '{page['title']}' as it was",
                       "b": {"id": page["id"], "backup_key": r["backup_key"]}}
        if kind == "restore":
            return self.call(host, "POST", f"{HELPER}/restore", body=b), None
        if kind == "create":
            rb = b.pop("rest_base")
            r = self.call(host, "POST", f"wp/v2/{rb}", body={**b, "status": "draft"})
            return r, {**base, "k": "trash", "d": f"move the new draft '{b.get('title')}' to the bin",
                       "b": {"id": r["id"], "rest_base": rb}}
        if kind == "trash":
            r = self.call(host, "DELETE", f"wp/v2/{b['rest_base']}/{b['id']}")
            return r, None
        raise AdsError(f"Internal: unknown WordPress step '{kind}'.")

    # ------------------------------------------------------------- building changes
    # (posts, pages, products and taxonomy terms such as WooCommerce product categories all work the same way)

    def _change(self, host: str, title: str) -> Change:
        return Change(None, title, where=f"WordPress: {self.sites[host][0]}")

    def _warn_builder(self, ch: Change, page: dict[str, Any]) -> None:
        if page.get("builder"):
            ch.warnings.append(f"This page is built with {page['builder'].title()}, which keeps its visible text "
                               "outside the normal content, so a content edit may not show on the page. Edit it in "
                               f"{page['builder'].title()} instead, or use SEO fields only.")
        if page.get("status") != "publish":
            ch.warnings.append(f"This page's status is '{page.get('status')}', not published.")

    def seo_change(self, url: str, fields: dict[str, Any]) -> Change:
        host = self.site(url)
        fields = {k: v for k, v in fields.items() if v is not None}
        if not fields:
            raise AdsError("Give at least one field to change.")
        if "seo_title" in fields and len(str(fields["seo_title"])) > 65:
            raise AdsError(f"The SEO title is {len(fields['seo_title'])} characters; keep it to 60 (65 at most).")
        if "meta_description" in fields and len(str(fields["meta_description"])) > 170:
            raise AdsError("The meta description is over 170 characters; keep it to about 155.")
        if fields.get("canonical"):
            fields["canonical"] = web_url(str(fields["canonical"]))
        page = self.page(host, url)
        ch = self._change(host, f"Change SEO fields of '{page['title']}'")
        cur = page.get("seo") or {}
        for k, v in fields.items():
            if cur.get(k) == v:
                continue
            ch.lines.append(f"{LABELS[k]}: {_short(cur.get(k))} -> {_short(v)}")
        if not ch.lines:
            raise AdsError("Those fields already have these values.")
        if fields.get("noindex"):
            ch.large.append("noindex removes this page from Google's results")
        if fields.get("canonical") and fields["canonical"].rstrip("/") != str(page.get("link", "")).rstrip("/"):
            ch.warnings.append("The canonical points to another page, so Google will rank that page instead of this one.")
        if page.get("seo_engine") == "none":
            ch.warnings.append("No SEO plugin is active, so the Zyppia SEO Helper prints these fields itself.")
        ch.lines.insert(0, f"{_where(page)[:-1]}, stored in {page.get('seo_engine')})")
        ch.gtm.append({"a": "wp", "h": host, "k": "seo", "d": f"set {', '.join(LABELS[k] for k in fields)} on "
                                                              f"'{page['title']}'", "b": {"id": page["id"], **fields}})
        return ch

    def schema_change(self, url: str, schema: dict[str, Any] | list[Any] | None) -> Change:
        host = self.site(url)
        page = self.page(host, url)
        ch = self._change(host, f"{'Set' if schema else 'Remove'} schema on '{page['title']}'")
        if schema:
            items = schema if isinstance(schema, list) else [schema]
            types = []
            for it in items:
                if not isinstance(it, dict) or not it.get("@type"):
                    raise AdsError("Each schema item needs an @type (e.g. FAQPage, Service, LocalBusiness, Article).")
                types.append(str(it["@type"]))
            if isinstance(schema, dict):
                schema.setdefault("@context", "https://schema.org")
            else:
                schema = {"@context": "https://schema.org", "@graph": schema}
            text = json.dumps(schema, ensure_ascii=False)
            if len(text) > 30000:
                raise AdsError("That schema is over 30,000 characters; keep it to what the page shows.")
            ch.lines.append(f"JSON-LD with {', '.join(types)} added to the page's <head>")
            if page.get("seo_engine") in ("yoast", "rankmath"):
                ch.warnings.append(f"{'Yoast' if page['seo_engine'] == 'yoast' else 'Rank Math'} also prints its own "
                                   "schema (WebPage, Organization). Don't add types it already outputs.")
            ch.warnings.append("Only mark up what the page visibly shows (e.g. FAQs that are on the page); "
                               "Google ignores or penalises schema that doesn't match the content.")
        else:
            text = ""
            ch.lines.append("remove the JSON-LD this connector added")
        ch.lines.insert(0, _where(page))
        ch.gtm.append({"a": "wp", "h": host, "k": "seo", "d": f"{'set' if text else 'remove'} schema on '{page['title']}'",
                       "b": {"id": page["id"], "schema": text}})
        return ch

    def edit_change(self, url: str, edits: list[dict[str, str]], prepend: str | None, append: str | None,
                    title: str | None = None, lines: list[str] | None = None, field: str | None = None) -> Change:
        host = self.site(url)
        if not edits and not prepend and not append:
            raise AdsError("Give edits (find and replace), or html to add at the start or end.")
        if len(edits) > 30:
            raise AdsError("At most 30 edits at once.")
        page = self.page(host, url, content=True, field=field)
        text = page.get("content") or ""
        new = apply_edits(text, edits, prepend, append)  # checks every find occurs exactly once
        if len(new) > MAX_CONTENT:
            raise AdsError("The page would be too long.")
        ch = self._change(host, title or f"Edit the {_field_label(page)} of '{page['title']}'")
        ch.lines.append(_where(page))
        if lines:
            ch.lines += lines
        else:
            for e in edits:
                i = text.find(e["find"])
                ch.lines.append(f"replace {_short(_context(text, i, i + len(e['find']), 0), 160)} with "
                                f"{_short(re.sub(r'<[^>]+>', '', e['replace']), 160)}")
            if prepend:
                ch.lines.append(f"add at the start: {_short(re.sub(r'<[^>]+>', '', prepend), 160)}")
            if append:
                ch.lines.append(f"add at the end: {_short(re.sub(r'<[^>]+>', '', append), 160)}")
        ch.lines.append(f"words before -> after: {len(re.sub(r'<[^>]+>', ' ', text).split())} -> "
                        f"{len(re.sub(r'<[^>]+>', ' ', new).split())}")
        self._warn_builder(ch, page)
        if page.get("block_editor") and (prepend or append) and "<!-- wp:" not in (prepend or "") + (append or ""):
            ch.warnings.append("The page uses the block editor; added HTML shows as a Classic block until edited.")
        ch.warnings.append("The current content is backed up on the site, and undo_change puts it back.")
        body = {"id": page["id"], "expect_md5": _md5(text), "edits": edits, "prepend": prepend, "append": append}
        if page.get("kind") == "term":
            body["field"] = page.get("content_field") or "description"
        ch.gtm.append({"a": "wp", "h": host, "k": "edit", "d": f"edit the {_field_label(page)} of '{page['title']}'",
                       "b": body})
        return ch

    def links_change(self, url: str, links: list[dict[str, str]], field: str | None = None) -> Change:
        host = self.site(url)
        if not links or len(links) > 20:
            raise AdsError("Give 1 to 20 links.")
        page = self.page(host, url, content=True, field=field)
        text = work = page.get("content") or ""
        edits, lines, skipped = [], [], []
        for ln in links:
            anchor, target = (ln.get("anchor_text") or "").strip(), (ln.get("target_url") or "").strip()
            if not anchor or not target:
                raise AdsError("Each link needs anchor_text and target_url.")
            target = web_url(target)
            if _host(target) != host:
                skipped.append(f"'{anchor}': {target} is on another site (use a normal content edit for outbound links)")
                continue
            if target.rstrip("/") == str(page.get("link", "")).rstrip("/"):
                skipped.append(f"'{anchor}': a page can't link to itself")
                continue
            if re.search(r'href=["\']' + re.escape(target.rstrip("/")) + r'/?["\']', work):
                skipped.append(f"'{anchor}': the page already links to {target}")
                continue
            span = find_linkable(work, anchor)
            if not span:
                skipped.append(f"'{anchor}': not found as plain text in the page (outside headings and links)")
                continue
            s, e = span
            find = unique_window(work, s, e)
            word = work[s:e]
            off = s - work.find(find)
            replace = find[:off] + f'<a href="{target}">{word}</a>' + find[off + len(word):]
            edits.append({"find": find, "replace": replace})
            lines.append(f"link '{word}' -> {target}: …{_context(work, s, e)}…")
            work = work.replace(find, replace, 1)  # later links are placed in the text as it will be
        if not edits:
            raise AdsError("None of the links could be placed: " + "; ".join(skipped))
        ch = self.edit_change(url, edits, None, None, title=f"Add {len(edits)} internal link(s) to '{page['title']}'",
                              lines=lines, field=page.get("content_field") if page.get("kind") == "term" else None)
        if skipped:
            ch.warnings.append("Skipped: " + "; ".join(skipped))
        return ch

    def draft_change(self, site: str, title: str, content: str, post_type: str, slug: str | None,
                     seo: dict[str, Any]) -> Change:
        host = self.site(site)
        if not title.strip() or not content.strip():
            raise AdsError("A draft needs a title and content (HTML).")
        if len(content) > MAX_CONTENT:
            raise AdsError("That content is too long.")
        st = self.status(host)
        if not st.get("ok"):
            raise AdsError(st["problem"])
        rest_base = "pages" if post_type == "page" else "posts"
        words = len(re.sub(r"<[^>]+>", " ", content).split())
        ch = self._change(host, f"Create the draft {post_type} '{title}'")
        ch.lines += [f"new {post_type} (draft, not published): '{title}'" + (f", address /{slug}/" if slug else ""),
                     f"{words} words, {len(re.findall(r'<h2', content, re.I))} H2 sections, "
                     f"{len(re.findall(r'<a ', content, re.I))} links"]
        body: dict[str, Any] = {"title": title, "content": content, "rest_base": rest_base}
        if slug:
            body["slug"] = re.sub(r"[^a-z0-9-]", "", slug.lower().replace(" ", "-"))[:100]
        ch.gtm.append({"a": "wp", "h": host, "k": "create", "d": f"create the draft '{title}'", "b": body, "s": "post_id"})
        seo = {k: v for k, v in seo.items() if v}
        if seo:
            ch.lines += [f"{LABELS[k]}: {_short(v)}" for k, v in seo.items()]
            ch.gtm.append({"a": "wp", "h": host, "k": "seo", "d": "set the draft's SEO fields",
                           "b": {"id": "${post_id}", **seo}})
        ch.warnings.append("It is saved as a draft. Someone should read it, add images and publish it in WordPress.")
        if words < 600:
            ch.warnings.append(f"Only {words} words: thin pages rarely rank. Consider expanding before publishing.")
        return ch


# --------------------------------------------------------------------- editing text safely


def apply_edits(text: str, edits: list[dict[str, str]], prepend: str | None, append: str | None) -> str:
    for e in edits:
        find = e.get("find") or ""
        if not find:
            raise AdsError("Each edit needs 'find' (exact text from the page) and 'replace'.")
        n = text.count(find)
        if n != 1:
            raise AdsError(f"The text {_short(find, 60)} is in the page {n} times; each 'find' must match exactly "
                           "once. Use wp_get_page with content to copy the exact text, and include more of it.")
        text = text.replace(find, e.get("replace") or "", 1)
    if prepend:
        text = prepend + "\n\n" + text
    if append:
        text = text + "\n\n" + append
    return text


def _inside(text: str, pos: int, open_re: str, close: str) -> bool:
    before = text[:pos].lower()
    return len(re.findall(open_re, before)) > before.count(close)


def find_linkable(text: str, anchor: str) -> tuple[int, int] | None:
    """First place the anchor text appears as visible text: not in a tag, link, heading, script or shortcode."""
    pat = re.compile(r"(?<![\w-])" + re.escape(anchor) + r"(?![\w-])", re.I)
    for m in pat.finditer(text):
        s, e = m.span()
        before = text[:s]
        if before.rfind("<") > before.rfind(">"):  # inside a tag's attributes
            continue
        if before.rfind("<!--") > before.rfind("-->"):  # inside a block comment
            continue
        if before.rfind("[") > before.rfind("]"):  # inside a shortcode
            continue
        if _inside(text, s, r"<a[\s>]", "</a>") or _inside(text, s, r"<h[1-6][\s>]", "</h") \
                or _inside(text, s, r"<script[\s>]", "</script>") or _inside(text, s, r"<button[\s>]", "</button>"):
            continue
        return s, e
    return None


def unique_window(text: str, s: int, e: int) -> str:
    """The shortest stretch around [s, e) that appears once in text, so the edit can find it again."""
    for pad in (0, 15, 30, 60, 120, 240):
        a, b = max(0, s - pad), min(len(text), e + pad)
        if text.count(text[a:b]) == 1:
            return text[a:b]
    return text[max(0, s - 400):e + 400]


# --------------------------------------------------------------------- tools

Url = Annotated[str, Field(description="The page's full address, https://... (a post or page on a connected WordPress site).")]


def register_wordpress_tools(mcp: FastMCP, w: Writer, settings: Settings) -> WordPress:
    wp = WordPress(settings)
    w.wp = wp

    @mcp.custom_route("/wp/connect", methods=["POST"])
    async def wp_connect(request: Request):
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "message": "Expected JSON."}, status_code=400)
        status, out = await anyio.to_thread.run_sync(wp.connect, body, w.sealer)
        return JSONResponse(out, status_code=status)

    @mcp.tool(annotations=READ_ONLY)
    async def wp_connect_site(
        site: Annotated[str, Field(description="The WordPress site's address, e.g. https://example.com")],
    ) -> dict[str, Any]:
        """Connect a WordPress site in one click: returns a link to the Zyppia SEO Helper plugin's Approve page on
        that site. The person opens it while logged in to WordPress (Editor or Administrator) and clicks Approve;
        the plugin makes an Application Password and sends it to this connector. Nobody types a password. Give the
        person the link and the steps; afterwards wp_list_sites shows the site."""
        return await w.run("wp_connect_site", None,
                           lambda user, grt: wp.connect_link(site, user, w.sealer, settings.public_url))

    def prepared(tool: str, build):
        return w.run(tool, None, lambda user, grt: w.preview(user, grt, build()))

    @mcp.tool(annotations=READ_ONLY)
    async def wp_list_sites() -> dict[str, Any]:
        """The WordPress sites this connector can change, and for each: whether the login works, the Zyppia SEO
        Helper plugin is active, which SEO plugin stores the fields (Yoast, Rank Math or none) and the user's rights."""

        def go(user, grt):
            wp.refresh(force=True)
            out = [wp.status(h) for h in sorted(wp.sites)]
            res: dict[str, Any] = {"sites": out}
            if not out:
                res["note"] = f"No WordPress sites are connected yet. {NOT_CONNECTED}"
            return res

        return await w.run("wp_list_sites", None, go)

    @mcp.tool(annotations=READ_ONLY)
    async def wp_get_page(
        url: Url,
        include_content: Annotated[bool, Field(description="Include the raw content (HTML/blocks), e.g. to copy exact text for wp_edit_content.")] = False,
        field: Annotated[str | None, Field(description=(
            "Category and tag pages only: which text to edit. Default 'description' (the text shown on the category "
            "page); wp_get_page lists others in content_fields, e.g. a theme's text below the products."))] = None,
    ) -> dict[str, Any]:
        """A WordPress post, page, product, or category/tag page (WooCommerce product categories too) by its address:
        ID, status, SEO title, meta description, focus keyword, canonical, noindex, schema, whether a page builder is
        used, and optionally its raw content (for a category: its description; content_fields lists other texts)."""
        return await w.run("wp_get_page", None, lambda user, grt: wp.page(wp.site(url), url, content=include_content,
                                                                         field=field))

    @mcp.tool(annotations=PREVIEW)
    async def wp_update_seo(
        url: Url,
        seo_title: Annotated[str | None, Field(description="Up to 60 characters, main search first.")] = None,
        meta_description: Annotated[str | None, Field(description="About 120-155 characters.")] = None,
        focus_keyword: str | None = None,
        canonical: Annotated[str | None, Field(description="Full address; usually the page itself.")] = None,
        noindex: Annotated[bool | None, Field(description="true hides the page from Google (needs extra confirmation).")] = None,
    ) -> dict[str, Any]:
        """Preview changing a WordPress page's SEO title, meta description, focus keyword, canonical or noindex
        (in Yoast SEO or Rank Math, whichever the site uses). Category and tag pages work too. Shows old -> new; apply_change makes it."""
        fields = dict(seo_title=seo_title, meta_description=meta_description, focus_keyword=focus_keyword,
                      canonical=canonical, noindex=noindex)
        return await prepared("wp_update_seo", lambda: wp.seo_change(url, fields))

    @mcp.tool(annotations=PREVIEW)
    async def wp_edit_content(
        url: Url,
        edits: Annotated[list[dict[str, str]] | None, Field(description=(
            "[{find: exact text from the page's raw content (must occur once), replace: new text/HTML}]."))] = None,
        prepend_html: Annotated[str | None, Field(description="HTML to add at the start, e.g. a direct-answer paragraph.")] = None,
        append_html: Annotated[str | None, Field(description="HTML to add at the end, e.g. an FAQ section.")] = None,
        field: Annotated[str | None, Field(description=(
            "Category and tag pages only: which text to edit. Default 'description' (the text shown on the category "
            "page); wp_get_page lists others in content_fields, e.g. a theme's text below the products."))] = None,
    ) -> dict[str, Any]:
        """Preview editing a WordPress page's content: exact find-and-replace edits, and/or HTML added at the start or
        end (new sections, FAQs, answer-first intros). Works on posts, pages, products and on category and tag pages
        (WooCommerce product categories too), where it edits the category description. The current text is backed up,
        and undo puts it back."""
        return await prepared("wp_edit_content", lambda: wp.edit_change(url, edits or [], prepend_html, append_html,
                                                                       field=field))

    @mcp.tool(annotations=PREVIEW)
    async def wp_add_internal_links(
        url: Annotated[str, Field(description="The page that gets the links (on a connected WordPress site).")],
        links: Annotated[list[dict[str, str]], Field(description=(
            "[{anchor_text: words already in the page, target_url: page on the same site}]. Each anchor's first "
            "plain-text use (not in headings or existing links) becomes the link."))],
        field: Annotated[str | None, Field(description=(
            "Category and tag pages only: which text to edit. Default 'description' (the text shown on the category "
            "page); wp_get_page lists others in content_fields, e.g. a theme's text below the products."))] = None,
    ) -> dict[str, Any]:
        """Preview adding internal links inside a page's existing text (internal_link_suggestions finds good ones).
        Shows each sentence; apply_change makes it, undo puts the old content back."""
        return await prepared("wp_add_internal_links", lambda: wp.links_change(url, links, field))

    @mcp.tool(annotations=PREVIEW)
    async def wp_set_schema(
        url: Url,
        schema: Annotated[dict[str, Any] | list[dict[str, Any]] | None, Field(description=(
            "JSON-LD object(s) with @type, e.g. FAQPage, Service, LocalBusiness, Article, Product. Empty removes "
            "what this connector added."))] = None,
    ) -> dict[str, Any]:
        """Preview adding (or removing) JSON-LD structured data on a WordPress page or category page, printed by the
        Zyppia SEO Helper."""
        return await prepared("wp_set_schema", lambda: wp.schema_change(url, schema))

    @mcp.tool(annotations=PREVIEW)
    async def wp_create_draft(
        site: Annotated[str, Field(description="The connected WordPress site, e.g. example.com.")],
        title: str,
        content_html: Annotated[str, Field(description="The full article or page in HTML (H2/H3 sections, lists, links).")],
        post_type: Literal["post", "page"] = "post",
        slug: Annotated[str | None, Field(description="Address, e.g. desert-safari-prices")] = None,
        seo_title: str | None = None,
        meta_description: str | None = None,
        focus_keyword: str | None = None,
    ) -> dict[str, Any]:
        """Preview creating a new blog post or page as a DRAFT (never published) with its SEO fields. Use after
        content_brief. A person reviews and publishes it in WordPress. Undo moves the draft to the bin."""
        seo = dict(seo_title=seo_title, meta_description=meta_description, focus_keyword=focus_keyword)
        return await prepared("wp_create_draft", lambda: wp.draft_change(site, title, content_html, post_type, slug, seo))

    return wp
