#!/usr/bin/env python3
"""mail.py - manage the job mailbox: Gmail via IMAP + SMTP with an app password, or via the Gmail API with OAuth
(for accounts without app passwords). Python 3.8+, stdlib only.
JSON on stdout. Never prints the password. Exit 0 ok, 1 error, 2 usage.

  python3 mail.py check                          login works? capabilities, special folders, SMTP login (or Gmail API)
  python3 mail.py auth [CLIENT_SECRET.json]      Gmail API: sign in once in a browser, save the refresh token (setup.sh google)
  python3 mail.py search "GMAIL QUERY" [--max 20] [--brief]   e.g. 'newer_than:3d -label:autopilot/seen'; "more": true = raise --max
                                                 (--brief: one line per message: id, date, sender, subject)
  python3 mail.py sweep [--since 30d|2h|EPOCH|ISO] [--max 100] [--all]   new mail in every folder incl. Spam (not Sent, Drafts,
                                                 Trash), one line each with a class hint by keyword; skips autopilot/seen unless --all
  python3 mail.py show ID.. [--chars 4000] [--full-links]   headers, text, links (text + URL minus tracking/sign-in parts), codes, attachments,
                                                 bounce info; full URLs only with --full-links
  python3 mail.py codes [--minutes 30] [--to ALIAS] [--from Y]   newest verification codes + verify/confirm links (all folders)
  python3 mail.py attachments ID [--out cv/]     save attachments; prints paths, sizes, sha256
  python3 mail.py labels | mklabel NAME          list / create labels (nested with "/")
  python3 mail.py label ID.. [--add L].. [--remove L]..   add/remove labels (missing labels are created)
  python3 mail.py archive|trash|untrash|spam|read|unread|star|unstar ID..
                                                 trash/spam refuse mail labelled Jobs/..., JobSearch/... or Job Search/... (except
                                                 .../Alerts and .../Accounts), starred or important
                                                 (--force only when the owner asked for that message to go)
  python3 mail.py delete ID.. --permanent        delete for ever (only messages already in Trash/Spam)
  python3 mail.py bounces [--hours 72]           delivery failures: failed recipient, reason, original subject
  python3 mail.py send --application ID --by NAME --to X --subject S (--body TEXT | --body-file letters/ID.txt) --attach CV
                                                 after track.py begin. Outside campaigns --application, --by and CV are optional.
                                                 NEW messages only (refuses Re:/Fwd: subjects; use reply)
  python3 mail.py reply ID --to ADDRESS --draft-hash HASH (--body TEXT | --body-file F) --approved "OWNER'S WORDS" [--attach F]..
                                                 after draft --reply-to-id, approve that draft and recipient; logs the hash in JOURNAL.md
  python3 mail.py draft [--to X] [--subject S] (--body TEXT | --body-file F) [--attach F].. [--reply-to-id ID]
                                                 saved to Drafts, never sent

IDs are Gmail message ids in hex, as in Gmail web URLs (a full mail.google.com link is accepted too); "thread" is
the Gmail thread id. On non-Gmail servers IDs are FOLDER:UID and labels are folders (labelling copies the message
into that folder). Search takes Gmail query syntax; on non-Gmail servers a subset is translated: from: to: cc:
subject: newer_than: older_than: after: before: (YYYY/MM/DD or epoch seconds) is:unread/read/starred has:attachment
label: in: -label: rfc822msgid: {a b} or a OR b, and plain words. newer_than: m = months, as in Gmail; use h for hours.

Config: ~/.config/job-autopilot/mail.env (mode 600), or the file named by $JOBS_MAIL_ENV:
  MAIL_USER=you@gmail.com   MAIL_APP_PASSWORD=xxxx xxxx xxxx xxxx (spaces are stripped)
  optional: MAIL_IMAP_HOST=imap.gmail.com MAIL_IMAP_PORT=993 MAIL_IMAP_SSL=1
            MAIL_SMTP_HOST=smtp.gmail.com MAIL_SMTP_PORT=465 MAIL_SMTP_SSL=1 (0 = require STARTTLS)
            MAIL_FROM_NAME="Full Name"   (display name on sent mail)
  Gmail API instead of IMAP/SMTP (guides/gmail-api.md; `mail.py auth CLIENT.json`, run by setup.sh google, writes these):
            MAIL_GOOGLE_CLIENT_ID=...  MAIL_GOOGLE_CLIENT_SECRET=...  MAIL_GOOGLE_REFRESH_TOKEN=...
            (access tokens are cached in ~/.local/state/job-autopilot/token.json, mode 600)
Python API: load_config(); `with imap() as b:` b.search(q, mx), b.show(id), b.label(id, add, remove), b.act(verb, id);
  send_message(to, subject, body, attachments=()) -> dict (new messages only).
"""
import base64, email, email.policy, getpass, hashlib, html, http.client, http.server, imaplib, json, mimetypes, os, re, secrets
import random, select, smtplib, socket, ssl, sys, threading, time, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr, formatdate, getaddresses, make_msgid, parseaddr, parsedate_to_datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

SPECIAL = ("All", "Trash", "Drafts", "Sent", "Junk", "Archive")
FALLBACK = {"Trash": ["Trash", "Deleted Items", "Deleted Messages", "Bin"], "Drafts": ["Drafts"], "Junk": ["Junk", "Spam"],
            "Sent": ["Sent", "Sent Items", "Sent Messages"], "Archive": ["Archive"]}
SYSTEM = {"inbox": "\\Inbox", "starred": "\\Starred", "important": "\\Important"}
LINK_HINT = re.compile(r"verif|confirm|magic|token|login|log-in|signin|sign-in|invite|activat|auth|password|reset", re.I)
CODE_RE = re.compile(r"(?<![\w#/.£$€@-])(\d{4,8}|\d{3} \d{3}|[A-Z0-9]{3,4}-[A-Z0-9]{3,4}|[A-Za-z0-9]{6,12})(?![\w/%@+-]|\.\d)")
CODE_HINT = re.compile(r"code|verif|otp|one[- ]time|passcode|\bpin\b|security", re.I)
ALNUM_HINT = re.compile(r"\b(codes?|verification|verify|otp|one[- ]time|passcode|security)\b", re.I)  # letters in codes: stricter
NOT_CODE = re.compile(r"promo|discount|voucher|coupon|referr|reference|\bref\b|job code|requisition|order (no|number|id)|invoice|post ?code|zip", re.I)
FOOTER = re.compile(r"©|\(c\)|copyright|unsubscribe|\b(LLC|Inc|Ltd|Limited|PLC|GmbH|Street|Avenue|Road|Floor|Suite|Parkway|"
                    r"Boulevard|Blvd)\b", re.I)  # company footers and addresses: a code's line never has these
URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
BOUNCE_SUBJ = re.compile(r"undeliver|delivery status notification|failure notice|returned mail|delivery fail|"
                         r"could not be delivered|mail delivery failed|delivery has failed", re.I)
HEADER_MSGID = "BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)]"
JOB_LABEL = re.compile(r"(^|/)jobs?[ _-]?(search)?(/|$)", re.I)  # Jobs/, JobSearch/, Job Search/...: application mail, kept
JOB_FREE = re.compile(r"/(alerts?|accounts?)$", re.I)  # ...except job alerts and used sign-up mail, which may go
RATE_LIMIT = re.compile(r"rateLimitExceeded|userRateLimitExceeded|RESOURCE_EXHAUSTED|quota exceeded|too many requests", re.I)
SWEEP_CLASSES = [(c, re.compile(r, re.I)) for c, r in [  # over sender, subject, snippet; first match wins; only a hint
    ("offer?", r"offer letter|(?:pleased|delighted|happy) to offer|offer of employment|job offer|(?:formal|verbal|conditional) offer|"
               r"employment contract|contract of employment|offer you (?:the |a )?(?:position|role)"),
    ("bounce", BOUNCE_SUBJ.pattern + r"|mailer-daemon|postmaster"),
    ("code", r"verification code|security code|one[- ]time (pass)?code|passcode|\botp\b|verify your (email|account)|"
             r"confirm your (email|account)|activate your account|sign[- ]?in (code|link)|login code|reset your password"),
    ("rejection", r"unfortunately|not (to )?(be )?progress|other candidates|unsuccessful|not been successful|regret to|"
                  r"decided to (move forward|proceed|pursue) with|no longer (being )?considered|position has been filled"),
    ("interview", r"interview|schedule a (call|chat|time)|book a (call|time|slot)|your availability|phone screen|calendly"),
    ("assessment", r"assessment|skills? test|hirevue|questionnaire|coding challenge|take-home|complete the (test|task)"),
    ("action", r"action required|please (?:respond|reply|provide|complete)|deadline|next steps?|additional information"),
    ("ack", r"received your application|thanks? (you )?for (applying|your application|your interest)|application (received|"
            r"submitted|confirmation)|successfully (applied|submitted)|we('ve| have) received"),
    ("alert", r"job alert|jobs? for you|new jobs|recommended jobs|matching jobs|jobs you may|jobs? (digest|picks)|similar jobs"),
]]
PRIORITY = ("offer?", "interview", "assessment", "action", "bounce", "rejection", "ack", "code", "other", "alert")

socket.setdefaulttimeout(60)


class MailError(Exception):
    pass


def load_config():
    path = os.path.expanduser(os.environ.get("JOBS_MAIL_ENV", "~/.config/job-autopilot/mail.env"))
    c = {"path": path}
    if os.path.isfile(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line.startswith("export "):
                line = line[7:]
            k, eq, v = line.partition("=")
            if eq and k.strip() and not k.strip().startswith("#"):
                c[k.strip()] = v.strip().strip("'\"")
    c["MAIL_APP_PASSWORD"] = c.get("MAIL_APP_PASSWORD", "").replace(" ", "")
    return c


def flag(v, default):
    return default if v in (None, "") else str(v).strip().lower() in ("1", "true", "yes", "on")


def q(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def out(obj, code=0):
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))
    sys.exit(code)


def scrub(text, cfg):
    pw = cfg.get("MAIL_APP_PASSWORD") or ""
    hide = [cfg.get(k) or "" for k in ("MAIL_GOOGLE_CLIENT_SECRET", "MAIL_GOOGLE_REFRESH_TOKEN", "_access_token")]
    for s in {pw, " ".join(pw[i:i + 4] for i in range(0, len(pw), 4)), *hide} - {""}:
        text = text.replace(s, "***")
    return text


def clean(text):
    lines = [re.sub(r"[ \t ​‌͏]+", " ", l).strip() for l in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def html_text(h):
    links = re.findall(r"""<a\b[^>]*?href\s*=\s*["'](https?://[^"']+)""", h, re.I)  # not <link> stylesheets
    h = re.sub(r"(?is)<(script|style|head)\b.*?</\1\s*>|<!--.*?-->", " ", h)
    h = re.sub(r"(?i)<br\s*/?>|</?(p|div|tr|li|ul|ol|h\d|table|section|header|footer)\b[^>]*>", "\n", h)
    h = re.sub(r"(?i)</t[dh]\s*>", " ", h)
    return html.unescape(re.sub(r"<[^>]+>", "", h)), [html.unescape(l) for l in links]


def anchors(msg):
    """{url: link text (or image alt text)} from the message's HTML parts."""
    out = {}
    for part in msg.walk():
        if part.get_content_type() == "text/html" and not part.get_filename():
            for u, t in re.findall(r"""<a\b[^>]*?href\s*=\s*["'](https?://[^"']+)["'][^>]*>(.*?)</a\s*>""", part_text(part), re.I | re.S):
                alt = re.search(r"""alt\s*=\s*["']([^"']+)""", t, re.I)
                name = clean(html.unescape(re.sub(r"<[^>]+>", " ", t))) or (html.unescape(alt.group(1)) if alt else "")
                out.setdefault(html.unescape(u).rstrip(".,;"), " ".join(name.split())[:80])
    return out


JOB_ARG = re.compile(r"jk|vjk|job_?id|gh_jid|vacancy_?id|requisition_?id", re.I)


def short_url(u):
    """Display origins and known job IDs only. Login links can encode secrets in the path too."""
    try:
        p = urllib.parse.urlsplit(u)
        if not p.hostname or p.scheme not in ("http", "https"):
            return "[hidden link]"
    except ValueError:
        return "[invalid link]"
    origin = f"{p.scheme}://{p.hostname}"
    pairs = urllib.parse.parse_qsl(p.query, keep_blank_values=True)
    keep = [(k, v) for k, v in pairs if JOB_ARG.fullmatch(k) and re.fullmatch(r"[a-zA-Z0-9_-]{1,24}", v)][:3]
    if LINK_HINT.search(urllib.parse.unquote(p.path)):
        keep = []
    qs = urllib.parse.urlencode(keep)
    return origin + "/…" + ("?" + qs if qs else "")


def shorten(text):
    return URL_RE.sub(lambda mo: short_url(mo.group()), text)


def parse(raw):
    return email.message_from_bytes(raw or b"", policy=email.policy.default)


def hdr(msg, name):
    if msg is None:
        return ""
    try:
        return str(msg.get(name, "") or "")
    except Exception:
        return str((msg.get_all(name) or [""])[0])


def part_text(part):
    try:
        return part.get_content()
    except Exception:
        raw = part.get_payload(decode=True) or b""
        try:
            return raw.decode(part.get_content_charset() or "utf-8", "replace")
        except LookupError:
            return raw.decode("utf-8", "replace")


def atts_of(msg):
    return [p for p in msg.walk() if not p.is_multipart() and (p.get_filename() or p.get_content_disposition() == "attachment")]


def text_of(msg):
    plain, htm, links = [], [], []
    for part in msg.walk():
        if part.is_multipart() or part.get_content_disposition() == "attachment" or part.get_filename():
            continue
        if part.get_content_type() == "text/plain":
            plain.append(part_text(part))
        elif part.get_content_type() == "text/html":
            t, l = html_text(part_text(part))
            htm.append(t)
            links += l
    text = clean("\n".join(plain) if any(p.strip() for p in plain) else "\n".join(htm))
    links = links or URL_RE.findall(text)  # the plain part repeats the HTML links with other tracking ids
    return text, list(dict.fromkeys(l.rstrip(".,;") for l in links))


def find_codes(text):
    """Codes near a hint word. Codes with letters need a stricter hint; letters-only ones must be mixed case and follow
    "code:"/"code is", or stand alone on the line after a hinted line ending in ":" (Greenhouse 8-character codes)."""
    text, found = URL_RE.sub(" ", text), []
    for mo in CODE_RE.finditer(text):
        c, a, b = mo.group(1), mo.start(1), mo.end(1)
        line = text[text.rfind("\n", 0, a) + 1:(text.find("\n", b) + 1 or len(text) + 1) - 1]
        if FOOTER.search(line):
            continue
        if re.fullmatch(r"[\d -]+", c) or "-" in c:
            ok = any(ch.isdigit() for ch in c) and not re.fullmatch(r"(19|20)\d\d", c) and CODE_HINT.search(text[max(0, a - 100):b + 30])
        else:
            before = text[max(0, a - 200):a]
            digits, mixed = any(ch.isdigit() for ch in c), any(ch.islower() for ch in c) and any(ch.isupper() for ch in c[1:])
            labelled = re.search(r"(code|passcode|otp)\s*(is)?\s*[:\-]?\s*$", before, re.I)
            word = re.fullmatch(r"\d+[A-Z]?[a-z]+|[A-Z]?[a-z]+\d+", c)  # micro1, 2026Hours: words glued to numbers
            ok = (any(ch.isalpha() for ch in c) and (digits or mixed) and not word and not NOT_CODE.search(before[-40:])
                  and (labelled or (ALNUM_HINT.search(before[-80:] if digits else before[-150:])
                                    and (digits or (line.strip() == c and before.rstrip().endswith(":"))))))
        if ok:
            found.append(c)
    return list(dict.fromkeys(found))[:5]


def is_bounce(msg):
    frm = hdr(msg, "From").lower()
    return (msg.get_content_type() == "multipart/report" or "mailer-daemon" in frm or "postmaster" in frm
            or bool(msg.get("X-Failed-Recipients")) or bool(BOUNCE_SUBJ.search(hdr(msg, "Subject"))))


def bounce_info(msg):
    rcpts, diag, status, orig = [], "", "", None
    for v in msg.get_all("X-Failed-Recipients") or []:
        rcpts += [a.strip() for a in str(v).split(",") if a.strip()]
    for part in msg.walk():
        ct = part.get_content_type()
        if ct == "message/delivery-status":
            for block in part.get_payload() or []:
                fr = block.get("Final-Recipient") or block.get("Original-Recipient")
                if fr:
                    rcpts.append(str(fr).split(";")[-1].strip())
                diag = diag or str(block.get("Diagnostic-Code", "")).split(";", 1)[-1].strip()
                status = status or str(block.get("Status", "") or "")
        elif ct == "message/rfc822" and orig is None and isinstance(part.get_payload(), list):
            orig = part.get_payload()[0]
        elif ct == "text/rfc822-headers" and orig is None:
            orig = email.message_from_string(part_text(part), policy=email.policy.default)
    text = text_of(msg)[0]
    if not rcpts:
        rcpts = re.findall(r"(?:delivered to|delivery to|recipients?:?|failed:)\s*<?([\w.+-]+@[\w-]+\.[\w.-]+)", text, re.I)[:3]
    if not diag:
        mo = re.search(r"\b([45]\d\d[ -](?:[45]\.\d+\.\d+)?.{0,200})", text)
        diag = mo.group(1).strip() if mo else ""
    return {"failed_recipients": list(dict.fromkeys(r.lower() for r in rcpts)), "status": status, "reason": diag[:300],
            "original_subject": hdr(orig, "Subject"), "original_message_id": hdr(orig, "Message-ID")}


def gm_labels(meta):
    i, labels = meta.find(b"X-GM-LABELS ("), []
    for mo in re.finditer(r'\s*(?:"((?:[^"\\]|\\.)*)"|([^\s()"]+)|(\)))', meta[i + 13:].decode("utf-8", "replace") if i >= 0 else ")"):
        if mo.group(3):
            break
        labels.append(re.sub(r"\\(.)", r"\1", mo.group(1)) if mo.group(1) is not None else mo.group(2))
    return labels


class Box:
    """One logged-in IMAP connection. Gmail: UIDs in the \\All folder, ids = X-GM-MSGID hex. Others: FOLDER:UID."""
    more = False  # set by search(): more messages matched than were returned

    def __init__(self, cfg):
        self.cfg, user, pw = cfg, cfg.get("MAIL_USER"), cfg.get("MAIL_APP_PASSWORD")
        if not user or not pw:
            raise MailError(f"MAIL_USER / MAIL_APP_PASSWORD missing in {cfg['path']}: the owner runs setup.sh mail "
                            "(app password) or setup.sh google (Gmail API, for accounts without app passwords)")
        use_ssl, host = flag(cfg.get("MAIL_IMAP_SSL"), True), cfg.get("MAIL_IMAP_HOST") or "imap.gmail.com"
        port = int(cfg.get("MAIL_IMAP_PORT") or (993 if use_ssl else 143))
        self.where = f"{host}:{port}"
        tls = ssl.create_default_context()
        self.m = imaplib.IMAP4_SSL(host, port, ssl_context=tls) if use_ssl else imaplib.IMAP4(host, port)
        if not use_ssl:
            self.m.starttls(ssl_context=tls)
        self.m.login(user, pw)
        typ, dat = self.m.capability()
        self.caps = set((dat[0] or b"").decode().upper().split()) if typ == "OK" else set(self.m.capabilities)
        self.gmail, self.sel = "X-GM-EXT-1" in self.caps, None
        self.load_folders()

    def load_folders(self):
        """Folder map from LIST; special folders by SPECIAL-USE flag, never by name ("[Google Mail]/Bin" exists)."""
        self.folders, self.special, self.delim = {}, {}, "/"
        for raw in self.m.list()[1]:
            if isinstance(raw, tuple):
                raw = raw[0] + b'"' + raw[1].replace(b'"', b'\\"') + b'"'
            mo = re.match(rb'\((.*?)\) (?:"((?:[^"\\]|\\.)*)"|NIL) (.*)$', raw or b"")
            if not mo:
                continue
            flags, d, name = mo.group(1).decode().split(), mo.group(2), mo.group(3).strip().decode("utf-8", "replace")
            if name.startswith('"'):
                name = re.sub(r'\\(.)', r'\1', name[1:-1])
            self.delim = d.decode() if d else self.delim
            self.folders[name] = flags
            for f in flags:
                if f[1:].capitalize() in SPECIAL:
                    self.special[f[1:].capitalize()] = name

    def folder(self, kind, create=False):
        if kind in self.special:
            return self.special[kind]
        lower = {n.lower(): n for n in self.folders}
        for cand in [c for n in FALLBACK.get(kind, []) for c in (n, "INBOX" + self.delim + n)]:
            if cand.lower() in lower:
                return lower[cand.lower()]
        if create and not self.gmail:
            self.m.create(q(kind))
            self.load_folders()
            return kind
        return None

    def specials(self):
        return {k: self.folder(k) for k in SPECIAL if self.folder(k)}

    def label_folder(self, label):
        kinds = {"trash": "Trash", "bin": "Trash", "spam": "Junk", "sent": "Sent", "drafts": "Drafts", "draft": "Drafts"}
        if label.lower() in ("inbox", "\\inbox"):
            return "INBOX"
        if label.lower() in kinds:
            return self.folder(kinds[label.lower()]) or kinds[label.lower()]
        return label if self.gmail else label.replace("/", self.delim)

    def select(self, folder, ro=True):
        if self.sel != (folder, ro):
            typ, dat = self.m.select(q(folder), readonly=ro)
            if typ != "OK":
                raise MailError(f"cannot open folder {folder}: {dat}")
            self.sel = (folder, ro)

    def uid(self, *args):
        typ, dat = self.m.uid(*args)
        if typ != "OK":
            raise MailError(f"{args[0]} failed: {dat}")
        return dat

    def uid_search(self, *crit):
        return (self.uid("SEARCH", *crit)[0] or b"").split()

    def gm_search(self, query):
        if query.isascii():
            return self.uid_search("X-GM-RAW", q(query))
        self.m.literal = query.encode()
        return self.uid_search("CHARSET", "UTF-8", "X-GM-RAW")

    def fetch(self, uids, body="BODY.PEEK[]"):
        """FETCH (one literal per message at most) -> [{"meta": bytes, "body": bytes}] in the order of uids."""
        if not uids:
            return []
        items = "UID FLAGS INTERNALDATE" + (" X-GM-MSGID X-GM-THRID X-GM-LABELS" if self.gmail else "") + (" " + body if body else "")
        res, cur = [], None
        for part in self.uid("FETCH", b",".join(uids).decode(), f"({items})"):
            if isinstance(part, tuple):
                cur = {"meta": part[0], "body": part[1]}
                res.append(cur)
            elif part and re.match(rb"\d+ \(", part):
                cur = {"meta": part, "body": b""}
                res.append(cur)
            elif part and cur is not None:
                cur["meta"] += part
        byuid = {mo.group(1): r for r in res for mo in [re.search(rb"UID (\d+)", r["meta"])] if mo}
        return [byuid[u] for u in uids if u in byuid]

    def msgid_of(self, u):
        recs = self.fetch([u], HEADER_MSGID)
        return hdr(parse(recs[0]["body"]), "Message-ID") if recs else ""

    def ident(self, folder, rec):
        if self.gmail:
            return format(int(re.search(rb"X-GM-MSGID (\d+)", rec["meta"]).group(1)), "x")
        return folder + ":" + re.search(rb"UID (\d+)", rec["meta"]).group(1).decode()

    def locate(self, mid):
        mid = mid.strip()
        if self.gmail:
            mid = mid.rstrip("/").rsplit("/", 1)[-1].split("#")[-1]
            if not re.fullmatch(r"[0-9a-fA-F]{1,16}", mid):
                raise MailError(f"bad message id {mid!r}")
            for kind in ("All", "Trash", "Junk", "Drafts"):
                if self.special.get(kind):
                    self.select(self.special[kind])
                    found = self.uid_search("X-GM-MSGID", str(int(mid, 16)))
                    if found:
                        return self.special[kind], found[-1]
            raise MailError(f"message {mid} not found")
        folder, _, u = mid.rpartition(":")
        if not folder or not u.isdigit():
            raise MailError(f"bad message id {mid!r} (expected FOLDER:UID)")
        if folder not in self.folders:
            raise MailError(f"message {mid} not found (no folder {folder})")
        self.select(folder)
        if not self.uid_search("UID", u):
            raise MailError(f"message {mid} not found")
        return folder, u.encode()

    def summary(self, folder, rec):
        msg, meta = parse(rec["body"]), rec["meta"]
        flags = (re.search(rb"FLAGS \(([^)]*)\)", meta) or re.search(b"()", b"")).group(1).decode()
        itime = imaplib.Internaldate2tuple(meta) or time.localtime()
        try:
            date = parsedate_to_datetime(hdr(msg, "Date")).isoformat()
        except Exception:
            date = time.strftime("%Y-%m-%dT%H:%M:%S", itime)
        d = {"id": self.ident(folder, rec), "thread": None, "date": date, "from": hdr(msg, "From"), "to": hdr(msg, "To"),
             "subject": hdr(msg, "Subject"), "labels": gm_labels(meta) if self.gmail else [folder.replace(self.delim, "/")],
             "unread": "\\Seen" not in flags, "starred": "\\Flagged" in flags,
             "snippet": shorten(re.sub(r"\s+", " ", text_of(msg)[0]))[:200], "has_attachments": bool(atts_of(msg)),
             "_t": time.mktime(itime), "_mid": hdr(msg, "Message-ID")}
        if self.gmail:
            d["thread"] = format(int(re.search(rb"X-GM-THRID (\d+)", meta).group(1)), "x")
            d["link"] = "https://mail.google.com/mail/u/0/#all/" + d["id"]
        return d

    def search(self, query, mx=20):
        if self.gmail:  # X-GM-RAW searches the selected folder; trash and spam are not in All Mail
            kinds = ["All"]
            if re.search(r"(^|\s)in:(trash|bin)\b", query):
                kinds = ["Trash"]
            elif re.search(r"(^|\s)in:spam\b", query):
                kinds = ["Junk"]
            elif re.search(r"(^|\s)in:anywhere\b", query):
                kinds = ["All", "Junk"] + ([] if re.search(r"(^|\s)-in:(trash|bin)\b", query) else ["Trash"])
            res, self.more = {}, False
            for kind in kinds:
                folder = self.special.get(kind) or self.special["All"]
                self.select(folder)
                uids = sorted(self.gm_search(query), key=int)
                self.more |= len(uids) > mx
                for r in self.fetch(uids[-mx:][::-1], "BODY.PEEK[]<0.300000>"):
                    s = self.summary(folder, r)
                    s["labels"] += {"Junk": ["\\Spam"], "Trash": ["\\Trash"]}.get(kind, [])
                    res.setdefault(s["id"], s)
            self.more |= len(res) > mx
            res = sorted(res.values(), key=lambda s: -s["_t"])[:mx]
        else:
            res = self.plain_search(query, mx)
        for r in res:
            r.pop("_t"), r.pop("_mid")
        return res

    def plain_search(self, query, mx):
        """Gmail query -> IMAP SEARCH over folders (labels); results deduped by Message-ID, newest first."""
        groups, want, excl, drop, after, until, has_att, start, alt = [], None, [], set(), 0, 2e10, False, None, False
        fold = lambda cs: cs[0] if len(cs) == 1 else ["OR"] + cs[0] + fold(cs[1:])  # IMAP OR takes two keys
        for brace, neg, key, val in re.findall(r'([{}])|(-?)(?:([a-z_]+):)?("[^"]*"|[^\s{}]+)', query):
            if brace:  # {a b c} = a OR b OR c
                if brace == "}" and start is not None and len(groups) > start:
                    groups[start:] = [fold(groups[start:])]
                start = len(groups) if brace == "{" else None
                continue
            if val == "OR" and not key and not neg:
                alt = bool(groups)
                continue
            val, key, c = val.strip('"'), key.lower(), []
            if key in ("from", "to", "cc", "subject"):
                c = ["HEADER", key.capitalize(), q(val)]  # substring match everywhere (some servers' FROM is exact)
            elif key in ("newer_than", "older_than"):
                mo = re.fullmatch(r"(\d+)([hdmy])", val)
                when = time.time() - (int(mo.group(1)) * {"h": 3600, "d": 86400, "m": 2592000, "y": 31536000}[mo.group(2)] if mo else 86400)
                c = ["SINCE" if key == "newer_than" else "BEFORE", time.strftime("%d-%b-%Y", time.localtime(when))]
                after = max(after, when) if key == "newer_than" else after
            elif key in ("after", "before"):  # YYYY/MM/DD, YYYY-MM-DD or epoch seconds (exact, filtered below)
                try:
                    when = int(val) if val.isdigit() else datetime.strptime(val.replace("-", "/"), "%Y/%m/%d").timestamp()
                except ValueError:
                    raise MailError(f"bad date in {key}:{val} (use YYYY/MM/DD or epoch seconds)")
                day = when + (86400 if key == "before" and val.isdigit() else 0)  # IMAP dates are whole days
                c = ["SINCE" if key == "after" else "BEFORE", time.strftime("%d-%b-%Y", time.localtime(day))]
                after, until = (max(after, when), until) if key == "after" else (after, min(until, when))
            elif key == "is":
                c = [{"unread": "UNSEEN", "read": "SEEN", "starred": "FLAGGED"}.get(val, "ALL")]
            elif key == "has":
                has_att = val == "attachment"
            elif key in ("label", "in"):
                if neg and key == "in" and val.lower() in ("sent", "drafts", "draft", "trash", "bin", "spam"):
                    drop.add(self.label_folder(val))
                elif neg:
                    excl.append(val)
                else:
                    want = val
            elif key == "rfc822msgid":
                c = ["HEADER", "Message-ID", q(val)]
            else:
                c = ["TEXT", q(val if not key else key + ":" + val)]
            if c:
                c = ["NOT"] + c if neg else c
                groups[-1:] = [["OR"] + groups[-1] + c] if alt else groups[-1:] + [c]
            alt = False
        crit = [x for g in groups for x in g]
        if want and want != "anywhere":
            folders = [self.label_folder(want)]
        else:
            skip = {self.folder(k) for k in (("Drafts",) if want == "anywhere" else ("Trash", "Junk", "Drafts"))}
            folders = [f for f, fl in self.folders.items() if "\\Noselect" not in fl and f not in skip]
        skip_mids, res, self.more = set(), {}, False
        for f in [self.label_folder(l) for l in excl]:
            if f in self.folders:
                self.select(f)
                skip_mids |= {hdr(parse(r["body"]), "Message-ID") for r in self.fetch(self.uid_search("ALL"), HEADER_MSGID)}
        for f in [f for f in folders if f in self.folders and f not in drop]:
            self.select(f)
            uids = self.uid_search(*(crit or ["ALL"]))
            # Seen copies can occupy many whole pages. Filtering only the newest page
            # would report "more" forever and never reach older unread applications.
            found = set()
            for end in range(len(uids), 0, -50):
                for r in self.fetch(uids[max(0, end - 50):end], "BODY.PEEK[]<0.300000>"):
                    s = self.summary(f, r)
                    if not after <= s["_t"] < until or (has_att and not s["has_attachments"]) or (s["_mid"] and s["_mid"] in skip_mids):
                        continue
                    key = s["_mid"] or s["id"]
                    found.add(key)
                    if key in res:
                        res[key]["labels"] += s["labels"]
                    else:
                        res[key] = s
                if len(found) > mx:
                    break
        self.more |= len(res) > mx
        return sorted(res.values(), key=lambda s: -s["_t"])[:mx]

    def message(self, mid):
        folder, u = self.locate(mid)
        self.select(folder)
        recs = self.fetch([u])
        if not recs:
            raise MailError(f"message {mid} not found")
        return folder, recs[0], parse(recs[0]["body"])

    def show(self, mid, chars=4000, full_links=False):
        folder, rec, msg = self.message(mid)
        text, links = text_of(msg)
        d, names = self.summary(folder, rec), anchors(msg)
        d.pop("_t"), d.pop("_mid"), d.pop("snippet")
        codes = find_codes(d["subject"] + "\n" + text)
        if not full_links:
            text = shorten(text)
            d["subject"] = shorten(d["subject"])
            links = [(shorten(names.get(l, "")), short_url(l)) for l in links]
        else:
            links = [(names.get(l, ""), l) for l in links]
        rcpt = hdr(msg, "Delivered-To") or hdr(msg, "X-Original-To")
        d.update({"cc": hdr(msg, "Cc"), "reply_to": hdr(msg, "Reply-To"), "message_id": hdr(msg, "Message-ID"),
                  "folder": folder, "text": text[:chars], "truncated": len(text) > chars,
                  "links": [{"text": t, "url": u} for t, u in links[:40]], "codes": codes,
                  "attachments": [{"index": i, "name": p.get_filename() or f"part{i}", "type": p.get_content_type(),
                                   "size": len(p.get_payload(decode=True) or b"")} for i, p in enumerate(atts_of(msg))]})
        if rcpt and rcpt.lower() not in {addr.lower() for _, addr in getaddresses([h for h in (d["to"], d["cc"]) if h])}:
            d["delivered_to"] = rcpt
        if is_bounce(msg):
            d["bounce"] = bounce_info(msg)
        return d

    def find_msgid(self, folder, mid, tries=1):
        for i in range(tries):
            self.select(folder)
            self.m.noop()
            uids = self.gm_search("rfc822msgid:" + mid.strip("<>")) if self.gmail else self.uid_search("HEADER", "Message-ID", q(mid))
            if uids:
                return self.ident(folder, self.fetch(uids[-1:], "")[0])
            time.sleep(2 if i + 1 < tries else 0)
        return None

    def ensure_label(self, label):
        f = self.label_folder(label)
        if f not in self.folders and f != "INBOX":
            typ, dat = self.m.create(q(f))
            if typ != "OK" and b"exist" not in b" ".join(x for x in dat if x).lower():
                raise MailError(f"cannot create label {label}: {dat}")
            self.load_folders()
        return f

    def store(self, mid, op, value):
        folder, u = self.locate(mid)
        self.select(folder, ro=False)
        self.uid("STORE", u, op, value)

    def expunge(self, u):  # UID EXPUNGE only touches this message
        if "UIDPLUS" not in self.caps:
            raise MailError("server cannot expunge one message safely (UIDPLUS required)")
        self.uid("STORE", u, "+FLAGS.SILENT", "(\\Deleted)")
        self.uid("EXPUNGE", u)

    def move(self, mid, dest):
        folder, u = self.locate(mid)
        if folder == dest:
            return mid
        self.select(folder, ro=False)
        msgid = None if self.gmail else self.msgid_of(u)
        if "MOVE" in self.caps:
            self.uid("MOVE", u, q(dest))
        else:
            if "UIDPLUS" not in self.caps:
                raise MailError("server cannot move one message safely (MOVE or UIDPLUS required)")
            self.uid("COPY", u, q(dest))
            self.expunge(u)
        return mid if self.gmail else (self.find_msgid(dest, msgid) if msgid else None)

    def label(self, mid, add=(), remove=()):
        if self.gmail:
            arg = lambda ls: "(" + " ".join(SYSTEM.get(l.lower().lstrip("\\")) or q(l) for l in ls) + ")"
            for l in add:
                SYSTEM.get(l.lower().lstrip("\\")) or self.ensure_label(l)
            if add:
                self.store(mid, "+X-GM-LABELS", arg(add))
            if remove:
                self.store(mid, "-X-GM-LABELS", arg(remove))
            return mid
        for l in add:
            f, (folder, u) = self.ensure_label(l), self.locate(mid)
            self.select(folder)
            self.uid("COPY", u, q(f))
        for l in remove:
            f, (folder, u) = self.label_folder(l), self.locate(mid)
            if f == "INBOX" == folder:
                mid = self.move(mid, self.folder("Archive", create=True))
            elif f in self.folders and f != folder:
                self.select(folder)
                msgid = self.msgid_of(u)
                self.select(f, ro=False)
                for x in self.uid_search("HEADER", "Message-ID", q(msgid)) if msgid else []:
                    self.expunge(x)
        return mid

    def protected(self, mid):
        """Why this message must not be trashed or marked spam (a Jobs/ label, starred, important), or ''."""
        folder, u = self.locate(mid)
        recs = self.fetch([u], body=None)
        if not recs:
            raise MailError(f"cannot check protection for {mid}")
        meta = recs[0]["meta"]
        labels = gm_labels(meta) if self.gmail else [folder.replace(self.delim, "/")]
        why = [l for l in labels if (JOB_LABEL.search(l) and not JOB_FREE.search(l)) or l in ("\\Starred", "\\Important")]
        if b"\\Flagged" in meta:
            why.append("starred")
        return ", ".join(dict.fromkeys(why))

    def act(self, verb, mid):
        """Returns the message's id afterwards (changes on non-Gmail servers when it moves folder)."""
        if verb in ("read", "unread", "star", "unstar"):
            self.store(mid, ("-" if verb.startswith("un") else "+") + "FLAGS.SILENT", "(\\Seen)" if "read" in verb else "(\\Flagged)")
            return mid
        if verb == "archive":
            return self.label(mid, remove=["Inbox"])
        if verb in ("trash", "spam"):  # Gmail: moving out of All Mail into Bin/Spam is what the web UI does
            return self.move(mid, self.folder("Trash" if verb == "trash" else "Junk", create=True))
        folder, u = self.locate(mid)
        if folder not in (self.folder("Trash"), self.folder("Junk")):
            raise MailError(f"{mid} is not in Trash/Spam" + ("; trash it first" if verb == "delete" else ""))
        if verb == "untrash":
            return self.move(mid, "INBOX")
        self.select(folder, ro=False)
        self.expunge(u)

    def append(self, kind, msg, flags):
        folder = self.folder(kind, create=True)
        typ, dat = self.m.append(q(folder), flags, imaplib.Time2Internaldate(time.time()), msg.as_bytes())
        if typ != "OK":
            raise MailError(f"APPEND to {folder} failed: {dat}")
        return self.find_msgid(folder, msg["Message-ID"], tries=3)

    def bounces(self, hours):
        query = f"newer_than:{max(1, hours)}h " + (
            '{from:mailer-daemon from:postmaster subject:undeliverable subject:"delivery status notification" '
            'subject:"failure notice" subject:"returned mail" subject:"delivery failure" subject:undelivered}' if self.gmail else "in:inbox")
        res, cutoff = [], time.time() - hours * 3600
        for s in self.search(query, 50):
            folder, rec, msg = self.message(s["id"])
            if is_bounce(msg) and time.mktime(imaplib.Internaldate2tuple(rec["meta"]) or time.localtime()) >= cutoff:
                res.append(dict({k: s[k] for k in ("id", "date", "from", "subject")}, **bounce_info(msg)))
        return res


GMAIL_LINK = "https://mail.google.com/mail/u/0/#all/"
API_BASE, TOKEN_URL = "https://gmail.googleapis.com/gmail/v1/users/me/", "https://oauth2.googleapis.com/token"
AUTH_URL, SCOPE = "https://accounts.google.com/o/oauth2/v2/auth", "https://mail.google.com/"
TOKEN_CACHE = "~/.local/state/job-autopilot/token.json"
EXPIRED = ("Google sign-in expired or revoked: run setup.sh google again (and make sure the OAuth app is Published, "
           "not Testing; Testing tokens expire after 7 days)")
API_SYS = {"INBOX": "\\Inbox", "STARRED": "\\Starred", "IMPORTANT": "\\Important", "SENT": "\\Sent", "DRAFT": "\\Draft",
           "TRASH": "\\Trash", "SPAM": "\\Spam"}
META = ["From", "To", "Subject", "Date", "Message-ID"]
FIELDS = "id,threadId,labelIds,snippet,internalDate,payload(headers,filename,parts(filename,parts(filename,parts(filename))))"


def setting(cfg, key, default):  # MAIL_GOOGLE_API_BASE / MAIL_GOOGLE_TOKEN_URL: test-only overrides
    return os.environ.get(key) or cfg.get(key) or default


def http_json(url, data=None, headers=None, method=None):
    """-> (HTTP status, parsed JSON body, or {"_text": first 200 characters})."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data, headers or {}, method=method), timeout=60) as r:
            status, body = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, body = e.code, e.read()
    except http.client.HTTPException as e:
        raise MailError(f"connection to Google failed: {type(e).__name__}: {e}")
    try:
        return status, json.loads(body or b"{}")
    except ValueError:
        return status, {"_text": re.sub(r"\s+", " ", html_text(body.decode("utf-8", "replace"))[0])[:200]}


def token_request(cfg, **fields):
    status, res = http_json(setting(cfg, "MAIL_GOOGLE_TOKEN_URL", TOKEN_URL), urllib.parse.urlencode(fields).encode(),
                            {"Content-Type": "application/x-www-form-urlencoded"})
    if res.get("error") == "invalid_grant" and fields["grant_type"] == "refresh_token":
        raise MailError(EXPIRED)
    if status != 200 or not res.get("access_token"):
        raise MailError(f"Google token request failed (HTTP {status}): {res.get('error') or res.get('_text')} {res.get('error_description', '')}")
    return res


def save_env(path, values):
    """Set these keys in mail.env (mode 600), keeping every other line."""
    keep = [l for l in (open(path, encoding="utf-8").read().splitlines() if os.path.isfile(path) else [])
            if re.sub(r"^export\s+", "", l).split("=", 1)[0].strip() not in values]
    fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(keep + [f"{k}={v}" for k, v in values.items()]) + "\n")
    os.replace(path + ".tmp", path)


def gid(mid):
    mid = mid.strip().rstrip("/").rsplit("/", 1)[-1].split("#")[-1]
    if not re.fullmatch(r"[0-9a-fA-F]{1,16}", mid):
        raise MailError(f"bad message id {mid!r}")
    return mid.lower()


class Api(Box):
    """Gmail REST API with an OAuth refresh token (setup.sh google). Same interface as Box; show() and bounces()
    are Box's, fed by message() and summary() below."""

    def __init__(self, cfg):
        self.cfg, miss = cfg, [k for k in ("MAIL_GOOGLE_CLIENT_ID", "MAIL_GOOGLE_CLIENT_SECRET", "MAIL_GOOGLE_REFRESH_TOKEN") if not cfg.get(k)]
        if miss:
            raise MailError(f"{', '.join(miss)} missing in {cfg['path']}: the owner runs setup.sh google")
        self.base = setting(cfg, "MAIL_GOOGLE_API_BASE", API_BASE).rstrip("/") + "/"
        self.gmail, self.caps, self.where, self.threads, self._folders = True, set(), self.base.split("/")[2], {}, None
        account = self.req("GET", "profile")["emailAddress"]
        if cfg.get("MAIL_USER") and cfg["MAIL_USER"].casefold() != account.casefold():
            raise MailError("signed-in Gmail account differs from MAIL_USER")
        cfg["MAIL_USER"] = account

    def token(self, fresh=False):
        """Access token: from this process, else the cache file (mode 600), else refreshed with the refresh token."""
        cfg, path = self.cfg, os.path.expanduser(TOKEN_CACHE)
        key = hashlib.sha256(cfg["MAIL_GOOGLE_REFRESH_TOKEN"].encode()).hexdigest()[:16]
        if not fresh and not cfg.get("_access_token"):
            try:
                c = json.load(open(path, encoding="utf-8"))
                cfg["_access_token"] = c["access_token"] if c["key"] == key and c["expires"] > time.time() + 120 else ""
            except (OSError, ValueError, KeyError):
                pass
        if fresh or not cfg.get("_access_token"):
            r = token_request(cfg, grant_type="refresh_token", refresh_token=cfg["MAIL_GOOGLE_REFRESH_TOKEN"],
                              client_id=cfg["MAIL_GOOGLE_CLIENT_ID"], client_secret=cfg["MAIL_GOOGLE_CLIENT_SECRET"])
            cfg["_access_token"] = r["access_token"]  # in cfg so scrub() hides it too
            try:
                os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
                # Concurrent helpers may refresh different credentials. Publish a complete file at once.
                with NamedTemporaryFile("w", dir=os.path.dirname(path), delete=False) as f:
                    try:
                        json.dump({"key": key, "access_token": r["access_token"], "expires": time.time() + int(r.get("expires_in", 3600))}, f)
                        f.flush()
                        os.replace(f.name, path)
                    finally:
                        Path(f.name).unlink(missing_ok=True)
            except OSError:
                pass
        return cfg["_access_token"]

    def req(self, method, path, body=None, **query):
        url = self.base + path + ("?" + urllib.parse.urlencode(query, doseq=True) if query else "")
        # A fresh token once after 401. Back off 2-4-8-16-32 s on rate limits (the per-user quota is shared by every
        # helper), and on 5xx or a dropped connection unless resending could duplicate a send or draft.
        fresh = renew = False
        again = method != "POST" or path.endswith(("/modify", "/trash", "/untrash"))
        for attempt in range(6):
            auth = "Bearer " + self.token(renew)  # outside the try: an expired sign-in fails at once, not after retries
            try:
                status, res = http_json(url, None if body is None else json.dumps(body).encode(),
                                        {"Authorization": auth, "Content-Type": "application/json"}, method)
            except (OSError, MailError) as e:
                status, res = 0, {"_text": f"connection failed: {type(e).__name__}: {e}"}
            renew = False
            if status == 401 and not fresh:
                fresh = renew = True
                continue
            limited = status == 429 or (status == 403 and RATE_LIMIT.search(json.dumps(res)))
            if attempt == 5 or not (limited or (again and (status == 0 or status >= 500))):
                break
            time.sleep(2 ** (attempt + 1) + random.random())
        if status >= 400 or status == 0:
            err = res.get("error") if isinstance(res.get("error"), dict) else {}
            msg = err.get("message") or res.get("_text") or str(res)[:200]
            hint = "; enable the Gmail API in the Cloud project (setup.sh google, step 3)" if "has not been used" in msg or "disabled" in msg else ""
            raise MailError(f"Gmail API {method} {path}: HTTP {status}: {msg}{hint}")
        return res

    def get1(self, mid, fmt="minimal"):
        try:
            return self.req("GET", "messages/" + gid(mid), format=fmt)
        except MailError as e:
            raise MailError(f"message {gid(mid)} not found") if re.search(r"HTTP (404|400)", str(e)) else e

    @property
    def folders(self):  # user label names; loaded on first use
        if self._folders is None:
            self.load_folders()
        return self._folders

    def load_folders(self):
        labels = self.req("GET", "labels").get("labels", [])
        self.ids = {l["name"]: l["id"] for l in labels}
        self.names = {l["id"]: l["name"] for l in labels if l.get("type") == "user"}
        self._folders = {n: [] for n in sorted(self.names.values())}

    def specials(self):
        return {"All": "(All Mail)", "Trash": "TRASH", "Drafts": "DRAFT", "Sent": "SENT", "Junk": "SPAM"}

    def label_folder(self, label):
        return "INBOX" if label.lower() in ("inbox", "\\inbox") else label

    def lid(self, label):
        """Label name -> id (system labels inbox/starred/important by name), or None."""
        if label.lower().lstrip("\\") in SYSTEM:
            return label.lstrip("\\").upper()
        self.folders  # loads self.ids
        return self.ids.get(label) or next((i for n, i in self.ids.items() if n.lower() == label.lower()), None)

    def ensure_label(self, label):
        parts = label.split("/")
        for name in ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]:  # parents first, so Gmail nests them
            if not self.lid(name):
                try:
                    r = self.req("POST", "labels", {"name": name, "labelListVisibility": "labelShow", "messageListVisibility": "show"})
                    self.ids[name], self.names[r["id"]], self._folders[name] = r["id"], name, []
                except MailError:
                    self.load_folders()  # created meanwhile by a helper?
                    if not self.lid(name):
                        raise
        return self.lid(label)

    def names_of(self, ids):
        self.folders  # loads self.names
        return [API_SYS.get(i) or self.names.get(i) for i in ids or [] if i in API_SYS or i in self.names]

    def summary(self, folder, rec):
        msg, ids, full = rec["msg"], rec.get("labelIds") or [], "has_attachments" not in rec  # full = raw message
        t = int(rec.get("internalDate") or 0) / 1000 or time.time()
        try:
            date = parsedate_to_datetime(hdr(msg, "Date")).isoformat()
        except Exception:
            date = datetime.fromtimestamp(t).isoformat()
        return {"id": rec["id"], "thread": rec.get("threadId"), "date": date, "from": hdr(msg, "From"), "to": hdr(msg, "To"),
                "subject": hdr(msg, "Subject"), "labels": self.names_of(ids), "unread": "UNREAD" in ids, "starred": "STARRED" in ids,
                "snippet": shorten(re.sub(r"\s+", " ", text_of(msg)[0] if full else html.unescape(rec["snippet"])))[:200],
                "has_attachments": bool(atts_of(msg)) if full else rec["has_attachments"],
                "_t": t, "_mid": hdr(msg, "Message-ID"), "link": GMAIL_LINK + rec["id"]}

    def meta(self, mid):
        """Headers, labels, snippet and attachment flag without the body (format=full, trimmed by `fields`)."""
        for extra in ({"fields": FIELDS}, {}):  # a rejected `fields` selector must not break searching
            try:
                rec = self.req("GET", "messages/" + mid, format="full", **extra)
                break
            except MailError as e:
                if "HTTP 404" in str(e):
                    return None  # deleted meanwhile: skip
                if not (extra and "HTTP 400" in str(e)):
                    return e
        has_file = lambda p: bool(p.get("filename")) or any(has_file(x) for x in p.get("parts", []))
        heads = "".join(h["name"] + ": " + " ".join(str(h.get("value", "")).splitlines()) + "\n"
                        for h in rec.get("payload", {}).get("headers", []) if h["name"].lower() in {m.lower() for m in META})
        rec.update(msg=email.message_from_string(heads + "\n", policy=email.policy.default), has_attachments=has_file(rec.get("payload", {})))
        rec.setdefault("snippet", "")
        return rec

    def search(self, query, mx=20):
        ids, page, pages = [], None, set()
        while len(ids) < mx:
            query_args = {"q": query, "maxResults": min(mx - len(ids), 500), "includeSpamTrash":
                          str(bool(re.search(r"(^|\s)in:(trash|bin|spam|anywhere)\b", query))).lower()}
            r = self.req("GET", "messages", **query_args, **({"pageToken": page} if page else {}))
            ids, page = ids + [m["id"] for m in r.get("messages", [])], r.get("nextPageToken")
            if not page:
                break
            if page in pages:
                raise MailError("Gmail returned a repeated page token; retry this sweep")
            pages.add(page)
        self.more = bool(page)
        self.token()
        with ThreadPoolExecutor(4) as pool:  # the per-user quota (~50 reads a second) is shared by every helper
            recs = list(pool.map(self.meta, ids))
        for e in recs:
            if isinstance(e, Exception):
                raise e
        return [{k: v for k, v in self.summary(None, r).items() if not k.startswith("_")} for r in recs if r]

    def message(self, mid):
        rec = self.get1(mid, "raw")
        rec["msg"] = msg = parse(base64.urlsafe_b64decode(rec["raw"] + "=" * (-len(rec["raw"]) % 4)))
        rec["meta"] = b"INTERNALDATE " + imaplib.Time2Internaldate(int(rec["internalDate"]) / 1000).encode()  # for Box.bounces
        self.threads[hdr(msg, "Message-ID")] = rec["threadId"]  # replies and reply drafts join this thread
        ids = rec.get("labelIds", [])
        return ("Trash" if "TRASH" in ids else "Spam" if "SPAM" in ids else "Drafts" if "DRAFT" in ids else "All Mail"), rec, msg

    def modify(self, mid, add=(), remove=()):
        self.req("POST", f"messages/{gid(mid)}/modify", {"addLabelIds": list(add), "removeLabelIds": list(remove)})
        return gid(mid)

    def label(self, mid, add=(), remove=()):
        return self.modify(mid, [self.ensure_label(l) for l in add], [i for i in map(self.lid, remove) if i])

    def protected(self, mid):
        labels = self.names_of(self.get1(mid).get("labelIds"))
        why = [l for l in labels if (JOB_LABEL.search(l) and not JOB_FREE.search(l)) or l in ("\\Starred", "\\Important")]
        return ", ".join(dict.fromkeys(why + (["starred"] if "\\Starred" in labels else [])))

    def act(self, verb, mid):
        mid = gid(mid)
        mods = {"read": ([], ["UNREAD"]), "unread": (["UNREAD"], []), "star": (["STARRED"], []), "unstar": ([], ["STARRED"]),
                "archive": ([], ["INBOX"]), "spam": (["SPAM"], ["INBOX"])}
        if verb in mods:
            return self.modify(mid, *mods[verb])
        if verb == "trash":
            self.req("POST", f"messages/{mid}/trash")
            return mid
        ids = self.get1(mid).get("labelIds", [])
        if not {"TRASH", "SPAM"} & set(ids):
            raise MailError(f"{mid} is not in Trash/Spam" + ("; trash it first" if verb == "delete" else ""))
        if verb == "untrash":  # back to the inbox, as on IMAP
            if "TRASH" in ids:
                self.req("POST", f"messages/{mid}/untrash")
            return self.modify(mid, ["INBOX"], ["SPAM"] if "SPAM" in ids else [])
        self.req("DELETE", "messages/" + mid)  # permanent; needs the https://mail.google.com/ scope

    def send(self, msg, draft=False):
        m = {"raw": base64.urlsafe_b64encode(msg.as_bytes()).decode()}
        if self.threads.get(hdr(msg, "In-Reply-To")):
            m["threadId"] = self.threads[hdr(msg, "In-Reply-To")]
        return self.req("POST", "drafts", {"message": m})["message"]["id"] if draft else self.req("POST", "messages/send", m)["id"]

    def append(self, kind, msg, flags):  # only Drafts here (Gmail files sent mail itself)
        return self.send(msg, draft=True)


def auth(path=None):
    """Installed-app OAuth (loopback + PKCE): sign in once, save the refresh token in mail.env. Prompts go to stderr."""
    cfg, say = load_config(), lambda s: print(s, file=sys.stderr, flush=True)
    cid, secret = cfg.get("MAIL_GOOGLE_CLIENT_ID"), cfg.get("MAIL_GOOGLE_CLIENT_SECRET")
    if path:
        j = json.load(open(os.path.expanduser(path), encoding="utf-8"))
        j = j.get("installed") or j.get("web") or {}
        cid, secret = j.get("client_id"), j.get("client_secret")
    if not (cid and secret) and sys.stdin.isatty():
        cid, secret = input("OAuth Client ID: ").strip(), getpass.getpass("Client secret (hidden): ").strip()
    if not (cid and secret):
        raise MailError("auth needs the downloaded OAuth client JSON (mail.py auth client_secret_....json) or a Client ID and secret")
    verifier, state, got = secrets.token_urlsafe(64), secrets.token_urlsafe(16), {}

    def take(qs):
        if qs.get("state", [None])[0] != state:
            return say("That address is from an older sign-in link: use the newest one.")
        got.update({k: qs[k][0] for k in ("code", "error") if qs.get(k)})

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            take(urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query))
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(("Signed in. Close this tab and go back to the terminal." if got.get("code") else
                              "job-autopilot sign-in: " + got.get("error", "waiting")).encode())

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    redirect = f"http://127.0.0.1:{srv.server_port}/"
    url = AUTH_URL + "?" + urllib.parse.urlencode(dict(
        client_id=cid, redirect_uri=redirect, response_type="code", scope=SCOPE, access_type="offline", prompt="consent", state=state,
        code_challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("="),
        code_challenge_method="S256", **({"login_hint": cfg["MAIL_USER"]} if cfg.get("MAIL_USER") else {})))
    say(f"\nOpen this link in a browser (any computer; or the agent's shared browser via browser.py share):\n\n{url}\n\n"
        "Choose the job mailbox account. On \"Google hasn't verified this app\": Advanced > Go to job-autopilot (unsafe).\n"
        "Tick full Gmail access if asked, then Continue. If the browser ends on a page that can't be reached\n"
        "(an address starting http://127.0.0.1), copy that whole address from the address bar and paste it here.\n")
    stdin_open, deadline = True, time.time() + 900
    while not got and time.time() < deadline:
        if stdin_open and select.select([sys.stdin], [], [], 0.5)[0]:
            line = sys.stdin.readline()
            stdin_open = bool(line)
            if line.strip():
                take(urllib.parse.parse_qs(line.strip().split("?", 1)[-1].split("#")[0]) if "code=" in line or "error=" in line
                     else {"code": [line.strip()], "state": [state]})
        elif not stdin_open:
            time.sleep(0.5)
    srv.shutdown()
    if not got.get("code"):
        raise MailError("sign-in " + (f"refused: {got['error']}" if got.get("error") else "timed out (15 minutes)") + "; run it again")
    res = token_request(cfg, grant_type="authorization_code", code=got["code"], client_id=cid, client_secret=secret,
                        redirect_uri=redirect, code_verifier=verifier)
    if SCOPE not in res.get("scope", SCOPE).split():
        raise MailError("full Gmail access was not granted (the box was unticked?); run it again and allow it")
    if not res.get("refresh_token"):
        raise MailError("Google sent no refresh token: remove job-autopilot at myaccount.google.com/permissions, then run it again")
    status, prof = http_json(setting(cfg, "MAIL_GOOGLE_API_BASE", API_BASE).rstrip("/") + "/profile",
                             headers={"Authorization": "Bearer " + res["access_token"]})
    if status != 200 or not prof.get("emailAddress"):
        msg = (prof.get("error") or {}).get("message", "") if isinstance(prof.get("error"), dict) else prof.get("_text", "")
        raise MailError(f"signed in, but the Gmail API refused (HTTP {status}): {msg} (is the Gmail API enabled in the project?)")
    save_env(cfg["path"], {"MAIL_USER": prof["emailAddress"], "MAIL_GOOGLE_CLIENT_ID": cid, "MAIL_GOOGLE_CLIENT_SECRET": secret,
                           "MAIL_GOOGLE_REFRESH_TOKEN": res["refresh_token"]})
    return {"ok": True, "user": prof["emailAddress"], "saved": cfg["path"], "refresh_token_length": len(res["refresh_token"])}


@contextmanager
def imap(cfg=None):
    cfg = cfg or load_config()
    if cfg.get("MAIL_GOOGLE_REFRESH_TOKEN"):  # Gmail API: nothing to log out of
        yield Api(cfg)
        return
    b = Box(cfg)
    try:
        yield b
    finally:
        try:
            b.m.logout()
        except Exception:
            pass


def build(cfg, to, subject, body, attachments=(), cc=None, orig=None):
    msg, user = EmailMessage(), cfg["MAIL_USER"]
    msg["From"] = formataddr((cfg["MAIL_FROM_NAME"], user)) if cfg.get("MAIL_FROM_NAME") else user
    msg["To"] = ", ".join(to) if isinstance(to, (list, tuple)) else to
    if cc:
        msg["Cc"] = ", ".join(cc) if isinstance(cc, (list, tuple)) else cc
    msg["Subject"], msg["Date"] = subject, formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=user.split("@")[-1])  # local id, so the copy in Sent can be found
    if hdr(orig, "Message-ID"):
        msg["In-Reply-To"] = hdr(orig, "Message-ID")
        msg["References"] = (re.sub(r"\s+", " ", hdr(orig, "References")) + " " + hdr(orig, "Message-ID")).strip()
    msg.set_content(body)
    for path in attachments:
        ctype = (mimetypes.guess_type(path)[0] or "application/octet-stream").split("/")
        with open(path, "rb") as f:
            msg.add_attachment(f.read(), maintype=ctype[0], subtype=ctype[1], filename=os.path.basename(path))
    return msg


def smtp_send(cfg, msg):
    """Send msg (or just test the login when msg is None). Returns refused recipients."""
    use_ssl, host = flag(cfg.get("MAIL_SMTP_SSL"), True), cfg.get("MAIL_SMTP_HOST") or "smtp.gmail.com"
    port = int(cfg.get("MAIL_SMTP_PORT") or (465 if use_ssl else 587))
    s = smtplib.SMTP_SSL(host, port, context=ssl.create_default_context()) if use_ssl else smtplib.SMTP(host, port)
    try:
        if not use_ssl:
            s.ehlo()
            if not s.has_extn("starttls"):
                raise MailError("SMTP requires TLS before authentication")
            s.starttls(context=ssl.create_default_context())
            s.ehlo()
        s.login(cfg["MAIL_USER"], cfg["MAIL_APP_PASSWORD"])
        return s.send_message(msg) if msg is not None else {}
    finally:
        try:
            s.quit()
        except Exception:
            pass


def recipient(values):
    """Collapse a single well-formed mailbox to its address. Never forward a raw Reply-To."""
    values = [values] if isinstance(values, str) else list(values or ())
    if len(values) != 1 or re.search(r"[\r\n]", str(values[0])):
        raise MailError("one recipient address required")
    header = email.policy.default.header_factory("To", str(values[0]))
    if header.defects or len(header.addresses) != 1:
        raise MailError("one valid recipient address required")
    addr = header.addresses[0].addr_spec
    if not re.fullmatch(r"[^\s,;<>@]+@[^\s,;<>@]+", addr):
        raise MailError("invalid recipient address")
    return addr


def deliver(b, msg, attachments):
    if isinstance(b, Api):
        mid, refused = b.send(msg), {}
    else:
        refused = smtp_send(b.cfg, msg)
        mid = b.find_msgid(b.special["All"], msg["Message-ID"], tries=5) if b.gmail else b.append("Sent", msg, "(\\Seen)")
    res = {"sent": True, "message_id": msg["Message-ID"], "id": mid, "to": msg["To"], "subject": msg["Subject"],
           "attachments": [os.path.basename(a) for a in attachments], "refused": refused}
    if b.gmail and mid:
        res["link"] = GMAIL_LINK + mid
    return res


def in_campaign():
    return any(Path(p).exists() for p in (".autopilot", "STATE.md", "applications.csv", "TARGET.md"))


def reserve(marker, msg):
    """Create one durable attempt record before dispatch. Never replay an ambiguous send."""
    marker.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with marker.open("x", encoding="utf-8") as f:
            f.write(msg["Message-ID"] + "\n")
            f.flush()
            os.fsync(f.fileno())
        fd = os.open(marker.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except FileExistsError:
        raise MailError(f"send already attempted; check Sent using the Message-ID in {marker} before any further action")


@contextmanager
def active_campaign():
    """Serialize dispatch reservations with pause and offer transitions."""
    import track
    with track.locked() as box:
        if track.campaign_status(box["rows"]) != "APPLYING":
            raise MailError("campaign is not active")
        yield box["rows"]


def reserve_application(app, worker, msg, path):
    import track
    with active_campaign() as rows:
        row = track.get(rows, app)
        if row["status"] != "SUBMITTING" or row["worker"] != worker:
            raise MailError("call track.py begin with this application and worker immediately before sending")
        # Check the final MIME payload, closing the window between reading and sending a changed CV.
        cv = next(msg.iter_attachments())
        if row["cv"] != str(path) or hashlib.sha256(cv.get_payload(decode=True)).hexdigest() != row["cv_sha256"]:
            raise MailError("attach exactly the CV recorded by track.py begin")
        # Reconciliation with proof of non-delivery changes notes, even for attempts in the same second.
        key = hashlib.sha256(json.dumps([row["updated"], row["notes"]]).encode()).hexdigest()[:16]
        reserve(Path("work/mail-applications") / f"{app}-{key}", msg)


def send_message(to, subject, body, attachments=(), cc=None, reply_to_id=None, cfg=None, application=None, worker=None):
    """New messages only. Replies use the approved draft flow below."""
    if cc or reply_to_id or re.match(r"\s*(re|fwd?|fw)\s*:", subject, re.I):
        raise MailError("new single-recipient mail only; use reply for an approved draft")
    addr = recipient(to)
    if in_campaign() or application or worker:
        if not (re.fullmatch(r"A\d+", application or "") and worker and len(attachments) == 1):
            raise MailError("campaign sends require --application ID --by NAME and exactly one --attach CV")
        path = Path(attachments[0]).resolve(strict=True).relative_to(Path.cwd())
        if path.parts[0] != "cv" or path.suffix.lower() not in {".pdf", ".docx", ".txt"}:
            raise MailError("campaign application attachment must be a CV in cv/")
        attachments = [path]
    with imap(cfg) as b:
        msg = build(b.cfg, addr, subject, body, attachments)
        if application:
            reserve_application(application, worker, msg, path)
        return deliver(b, msg, attachments)


def reply_draft(b, mid, body, attachments):
    """Fingerprint exactly what will be delivered, including recipient, thread and attachment bytes."""
    orig = b.message(mid)[2]
    to = recipient(orig.get_all("Reply-To") or orig.get_all("From"))
    subj = "Re: " + re.sub(r"^\s*re\s*:\s*", "", hdr(orig, "Subject"), flags=re.I)
    msg = build(b.cfg, to, subj, body, attachments, orig=orig)
    headers = [hdr(msg, k) for k in ("From", "To", "Subject", "In-Reply-To", "References")]
    parts = [(p.get_content_type(), p.get_filename(), hashlib.sha256(p.get_payload(decode=True)).hexdigest())
             for p in msg.walk() if not p.is_multipart()]
    digest = hashlib.sha256(json.dumps([gid(mid) if b.gmail else mid, headers, parts]).encode()).hexdigest()
    return msg, digest


def approved_reply(b, mid, addr, body, attachments, digest):
    msg, expected = reply_draft(b, mid, body, attachments)
    if recipient(addr) != msg["To"] or digest != expected:
        raise MailError("draft or recipient changed; draft again and obtain fresh approval")
    marker = Path("work/replies") / expected
    if in_campaign():
        with active_campaign():
            reserve(marker, msg)
    else:
        reserve(marker, msg)
    res = deliver(b, msg, attachments)
    with open("JOURNAL.md", "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M', time.gmtime())} REPLY approved draft {expected} sent {res['id']}\n")
    return dict(res, journal=True)


def since_of(v):
    mo = re.fullmatch(r"(\d+)([hd])", v)
    if mo:
        return time.time() - int(mo.group(1)) * (3600 if mo.group(2) == "h" else 86400)
    try:
        return int(v) if v.isdigit() else datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
    except ValueError:
        raise MailError("--since takes 3d, 2h, epoch seconds or an ISO time like 2026-10-21T09:00")


def classify(s):
    text = " ".join((s["from"], s["subject"], s.get("snippet", s.get("text", "")[:400])))
    return next((c for c, rx in SWEEP_CLASSES if rx.search(text)), "other")


def brief(s, cls=None):
    """One line: id, local date, sender (name <domain>), [class,] subject, [spam]/[trash]."""
    name, addr = parseaddr(s["from"])
    who = (name or addr)[:30] + (f" <{addr.split('@')[-1]}>" if name and "@" in addr else "")
    try:
        when = datetime.fromisoformat(s["date"]).astimezone().strftime("%m-%d %H:%M")
    except (ValueError, TypeError):
        when = str(s["date"])[:16]
    where = "".join(f" [{w}]" for w, l in (("spam", "\\Spam"), ("trash", "\\Trash")) if l in s["labels"])
    subject = shorten(" ".join(s["subject"].split()))[:100]
    return f"{s['id']} {when} " + (f"{cls:<10} " if cls else "") + f"{shorten(who)} | {subject}{where}"


def sweep_floor(user):
    """Keep the original horizon fixed. Only applying autopilot/seen acknowledges a message."""
    key = hashlib.sha256(user.casefold().encode()).hexdigest()[:16]
    path = Path("work") / f"mail-sweep-{key}.json"
    path.parent.mkdir(mode=0o700, exist_ok=True)
    since = int(since_of("30d"))
    if Path("STATE.md").is_file():  # include the gap on upgrades from pre-checkpoint campaigns
        last = re.search(r"Last mail sweep \(UTC\):\s*(\d{4}-\d\d-\d\d[ T]\d\d:\d\d)", Path("STATE.md").read_text(encoding="utf-8"))
        if last:
            since = min(since, int(since_of(last.group(1) + "Z")) - 86400)
    try:
        with path.open("x", encoding="utf-8") as f:
            json.dump({"since": since}, f)
    except FileExistsError:
        since = int(json.loads(path.read_text(encoding="utf-8"))["since"])
    return since


def sweep(b, since, limit, include_seen):
    # Use server receipt time. The sender's Date header can be weeks off.
    query = f"in:anywhere after:{int(since)} -in:sent -in:drafts -in:trash"
    if not include_seen:
        query += " -label:autopilot/seen"
    rows = {s["id"]: s for s in b.search(query, limit)}
    more = b.more
    if more and b.gmail:
        # A burst of job alerts should not bury an older action. Review the
        # backlog in further passes after labelling the completed messages.
        urgent = " {subject:offer subject:contract subject:interview subject:assessment subject:deadline}"
        rows.update((s["id"], s) for s in b.search(query + urgent, min(limit, 40)))
    ranked = sorted(rows.values(), key=lambda s: PRIORITY.index(classify(s)))[:limit]
    return {"since": datetime.fromtimestamp(since).astimezone().isoformat(timespec="seconds"),
            "count": len(ranked), "more": more, "messages": [brief(s, classify(s)) for s in ranked]}


def parse_args(argv, flags=("--permanent", "--force", "--full-links", "--brief", "--all")):
    pos, opt, i = [], {}, 0
    while i < len(argv):
        if argv[i] in flags:
            opt.setdefault(argv[i], []).append(True)
        elif argv[i].startswith("--"):
            if i + 1 >= len(argv) or argv[i + 1].startswith("--"):
                out({"error": "missing value for " + argv[i]}, 2)
            opt.setdefault(argv[i], []).append(argv[i + 1])
            i += 1
        else:
            pos.append(argv[i])
        i += 1
    return pos, opt


CMDS = ("auth check search sweep show codes attachments labels mklabel label archive trash untrash spam read unread star unstar "
        "delete bounces send reply draft").split()


def main(argv):
    cmd = argv[0] if argv else None
    if cmd not in CMDS:
        print(__doc__)
        sys.exit(2)
    pos, opt = parse_args(argv[1:])
    one = lambda k, d=None: opt.get(k, [d])[-1]
    if cmd == "send" and in_campaign() and one("--body-file"):
        path = Path(one("--body-file")).resolve(strict=True).relative_to(Path.cwd())
        if not re.fullmatch(r"A\d+", one("--application", "")) or path != Path("letters") / f"{one('--application')}.txt":
            out({"error": "campaign application text belongs in letters/ID.txt"}, 2)
    body = Path(one("--body-file")).read_text(encoding="utf-8") if one("--body-file") else one("--body")
    cfg = load_config()
    if cmd in ("search", "sweep") and int(one("--max", 100)) < 1:
        out({"error": "--max must be positive"}, 2)
    if cmd == "auth":
        out(auth(pos[0] if pos else None))
    if cmd in ("send", "reply", "draft"):
        allowed = {"--to", "--body", "--body-file", "--attach"} | {
            "send": {"--subject", "--application", "--by"},
            "draft": {"--subject", "--reply-to-id"},
            "reply": {"--approved", "--draft-hash"},
        }[cmd]
        if any(k not in allowed or (k != "--attach" and len(v) > 1) for k, v in opt.items()):
            out({"error": f"unknown or duplicate option for {cmd}"}, 2)
        if body is None or not body.strip() or ("--body-file" in opt and "--body" in opt) or len(pos) != int(cmd == "reply"):
            out({"error": "provide one nonempty --body or --body-file and a message ID for replies only"}, 2)
        attachments = opt.get("--attach", [])
        if cmd == "send":
            if not (one("--to") and one("--subject")) or "--reply-to-id" in opt:
                out({"error": "send requires a new message with --to and --subject"}, 2)
            if re.match(r"\s*(re|fwd?|fw)\s*:", one("--subject"), re.I):
                out({"error": "send is for NEW messages only; use reply ID ... --approved"}, 2)
            out(send_message(one("--to"), one("--subject"), body, attachments, cfg=cfg,
                             application=one("--application"), worker=one("--by")))
        if cmd == "reply":
            if not ((one("--approved") or "").strip() and one("--to") and one("--draft-hash")):
                out({"error": "reply needs --to, --draft-hash and the owner's approval words in --approved"}, 2)
            with imap(cfg) as b:
                out(approved_reply(b, pos[0], one("--to"), body, attachments, one("--draft-hash")))
        with imap(cfg) as b:
            digest = None
            if one("--reply-to-id"):
                if one("--to") or one("--subject"):
                    out({"error": "a reply draft derives its recipient and subject from the original message"}, 2)
                msg, digest = reply_draft(b, one("--reply-to-id"), body, attachments)
            else:
                if not one("--subject"):
                    out({"error": "draft needs --to and --subject, or --reply-to-id"}, 2)
                msg = build(cfg, recipient(one("--to")), one("--subject"), body, attachments)
            out({"draft": True, "id": b.append("Drafts", msg, "(\\Draft \\Seen)"), "to": msg["To"], "subject": msg["Subject"],
                 "message_id": msg["Message-ID"], "draft_hash": digest})
    with imap(cfg) as b:
        if cmd == "check" and isinstance(b, Api):
            res = {"ok": True, "backend": "api", "user": cfg["MAIL_USER"], "account": cfg["MAIL_USER"],
                   "api": b.where, "refresh_token_length": len(cfg["MAIL_GOOGLE_REFRESH_TOKEN"]), "gmail": True,
                   "labels": len(b.folders), "special": b.specials()}
            out(res)
        if cmd == "check":
            res = {"ok": True, "backend": "imap", "user": cfg["MAIL_USER"], "password_length": len(cfg["MAIL_APP_PASSWORD"]), "imap": b.where,
                   "gmail": b.gmail, "capabilities": sorted(b.caps), "folders": len(b.folders), "special": b.specials()}
            try:
                smtp_send(cfg, None)
                res["smtp"] = "ok"
            except Exception as e:
                res["smtp"] = "failed: " + scrub(str(e), cfg)[:200]
                res["ok"] = False
            out(res, 0 if res["ok"] else 1)
        if cmd == "search" and pos:
            res = b.search(pos[0], int(one("--max", 20)))
            for row in res:
                row["subject"] = shorten(row["subject"])
            out({"count": len(res), "more": b.more, "messages": [brief(s) for s in res] if "--brief" in opt else res})
        if cmd == "sweep":
            since = since_of(one("--since")) if one("--since") else sweep_floor(cfg["MAIL_USER"])
            out(sweep(b, since, int(one("--max", 100)), "--all" in opt))
        if cmd == "show" and pos:
            res = [b.show(i, int(one("--chars", 4000)), "--full-links" in opt) for i in pos]
            out(res[0] if len(res) == 1 else {"count": len(res), "messages": res})
        if cmd == "codes":  # all folders (codes land in Spam too); --to keeps one helper to its own alias
            mins, alias = int(one("--minutes", 30)), (one("--to") or "").lower()
            query = f"in:anywhere after:{int(time.time() - mins * 60)}" + "".join(f" {k}:{one('--' + k)}" for k in ("to", "from") if one("--" + k))
            res = []
            for s in b.search(query, 30):
                d = b.show(s["id"], 20000, full_links=True)
                rcpts = getaddresses([h for h in (d["to"], d["cc"], d.get("delivered_to")) if h])
                if alias and alias not in {addr.lower() for _, addr in rcpts}:
                    continue
                links = [x["url"] for x in d["links"] if LINK_HINT.search(x["url"] + " " + x["text"])][:5]
                if d["codes"] or links:
                    res.append(dict({k: d[k] for k in ("id", "date", "from", "to", "subject", "codes")}, links=links))
            out({"count": len(res), "messages": res[:10]})
        if cmd == "attachments" and pos:
            outdir, saved = one("--out", "."), []
            os.makedirs(outdir, exist_ok=True)
            for i, p in enumerate(atts_of(b.message(pos[0])[2])):
                data = p.get_payload(decode=True) or b""
                name = re.sub(r"[^\w.\- ()–]+", "_", os.path.basename(p.get_filename() or f"part{i}")).strip(" .") or f"part{i}"
                stem, ext = os.path.splitext(name)
                for n in range(10000):
                    path = os.path.join(outdir, name if n == 0 else f"{stem}-{n}{ext}")
                    try:
                        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                        break
                    except FileExistsError:
                        continue
                else:
                    raise MailError("too many attachments with this name; use another --out directory")
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                saved.append({"index": i, "path": path, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
            out({"saved": saved})
        if cmd == "labels":
            hide = set(b.specials().values()) | {"INBOX"}
            out({"labels": [f if b.gmail else f.replace(b.delim, "/") for f in sorted(b.folders)
                            if f not in hide and f.split("/")[0] not in ("[Gmail]", "[Google Mail]")], "special": b.specials()})
        if cmd == "mklabel" and pos:
            existed = b.label_folder(pos[0]) in b.folders
            b.ensure_label(pos[0])
            out({"label": pos[0], "created": not existed})
        if cmd == "label" and pos and (opt.get("--add") or opt.get("--remove")):
            if any(l.strip().lower().lstrip("\\") in {"trash", "bin", "spam", "junk"} for l in opt.get("--add", [])):
                out({"error": "use trash or spam so message protections are checked"}, 2)
            out({"labelled": [{"id": i, "now": b.label(i, opt.get("--add", []), opt.get("--remove", []))} for i in pos],
                 "added": opt.get("--add", []), "removed": opt.get("--remove", [])})
        if cmd in ("trash", "spam", "delete") and pos and ("--force" not in opt or cmd == "delete"):
            for i in pos:
                why = b.protected(i)
                if not why:
                    hint = classify(b.show(i, 400))
                    if hint in {"ack", "interview", "assessment", "offer?", "rejection", "bounce"}:
                        why = hint
                if why:
                    out({"error": f"refused: {i} is protected ({why}). Keep it and review the classification."}, 2)
        if cmd in ("archive", "trash", "untrash", "spam", "read", "unread", "star", "unstar") and pos:
            out({"action": cmd, "done": [{"id": i, "now": b.act(cmd, i)} for i in pos]})
        if cmd == "delete" and pos:
            if "--permanent" not in opt:
                out({"error": "refused: delete is permanent; pass --permanent (only works on messages in Trash/Spam)"}, 2)
            out({"deleted": [b.act("delete", i) or i for i in pos]})
        if cmd == "bounces":
            res = b.bounces(int(one("--hours", 72)))
            out({"count": len(res), "bounces": res})
    print(__doc__)
    sys.exit(2)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (MailError, imaplib.IMAP4.error, smtplib.SMTPException, OSError, ValueError, KeyError) as e:
        out({"error": scrub(f"{type(e).__name__}: {e}", load_config())[:500]}, 1)
