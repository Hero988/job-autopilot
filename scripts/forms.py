#!/usr/bin/env python3
"""Read or fill one application page in the running job browser. Never advances or submits."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

import browser
import track


class FormError(Exception):
    pass


# Playwright locators also search open shadow roots. Keep handles, not nth() lookups:
# a conditional question inserted mid-fill must never receive the next answer.
CONTROLS = "input,textarea,select,[role=combobox],[role=textbox],[contenteditable=true]"
INSPECT = r"""elements => {
    const visible = el => el.getClientRects().length > 0 &&
        !['hidden','collapse'].includes(getComputedStyle(el).visibility)
    const clean = s => (s || '').replace(/\s+/g,' ').trim()
    const human = /captcha|turnstile|verify (?:that )?you(?:'re| are) (?:a )?human|i.m not a robot|one[- ]time[- ](?:code|password)|\botp\b|(?:sms|verification|security|authentication) code|selfie|identity check/i
    const challenge = [...document.querySelectorAll('iframe,[class~="g-recaptcha"],.h-captcha,.cf-turnstile')]
        .some(el => visible(el) && human.test([el.src,el.title,el.className].join(' '))) ||
        /verify (?:that )?you(?:'re| are) (?:a )?human|i.m not a robot/i.test(document.body?.innerText)
    const controls = elements.map(el => {
        if (['button','hidden','image','reset','submit'].includes(el.type) ||
            (!visible(el) && el.type !== 'file')) return null
        const attr = name => el.getAttribute(name) || ''
        const refs = name => clean(attr(name).split(/\s+/).map(
            id => el.getRootNode().getElementById(id)?.textContent).join(' '))
        const type = el.tagName === 'SELECT' ? 'select' : el.type || 'custom'
        const group = clean(el.closest('fieldset')?.querySelector('legend')?.innerText)
        const label = refs('aria-labelledby') || clean(attr('aria-label')) ||
            clean(Array.from(el.labels || [], l => {
                const c = l.cloneNode(true)
                c.querySelectorAll('input,select,textarea,button').forEach(e => e.remove())
                return c.textContent
            }).join(' ')) || clean(attr('placeholder')) || attr('name') || el.id
        const hint = [label,group,attr('autocomplete'),el.name,el.id,attr('placeholder')].join(' ')
        const blocked = human.test(hint) ? 'human check' :
            type === 'password' || /password|passcode|secret\b|token|cc-number|cc-csc|bank account|passport number|social security number/i.test(hint) ?
                'sensitive' : el.matches(':disabled,[aria-disabled=true]') || el.readOnly ? 'locked' :
                ['color','range','custom'].includes(type) || (type !== 'select' &&
                attr('role') === 'combobox') ? 'custom widget' : ''
        const toggle = ['radio','checkbox'].includes(type)
        const required = !!el.required || attr('aria-required') === 'true'
        const filled = toggle ? el.checked : type === 'file' ? !!el.files.length : !!el.value
        const missing = !!el.validity?.valueMissing || (required && !filled &&
            !(type === 'radio' && el.name && Array.from(el.form?.elements ||
                el.getRootNode().querySelectorAll('input')).some(
                    r => r.type === 'radio' && r.name === el.name && r.checked)))
        const field = {type,label,required,filled,missing,
            invalid: el.validity?.valid === false || attr('aria-invalid') === 'true'}
        if (el.form?.action) {
            const target = new URL(el.form.action, document.baseURI).origin
            if (target !== location.origin) field.action_origin = target
        }
        if (group) field.group = group
        if (blocked) field.blocked = blocked
        for (const k of ['min','max','step','minlength','maxlength','pattern','accept','placeholder'])
            if (attr(k)) field[k] = attr(k)
        if (el.multiple) field.multiple = true
        if (!visible(el)) field.hidden = true
        if (type === 'select') {
            field.options = Array.from(el.options, o => o.matches(':disabled') ? null : o.label)
            field.selected = Array.from(el.selectedOptions, o => o.label)
        }
        // Private identity includes routing, but no entered values or file paths.
        return {field, identity:[el.id,el.name,el.form?.action,el.form?.method,el.autocomplete]}
    })
    return {challenge,controls,origin:location.origin,url:location.href,load:performance.timeOrigin}
}"""


def inspect(page, tab):
    if urlsplit(page.url).scheme not in ("http", "https"):
        raise FormError("Use an employer's HTTP(S) page.")
    fields, bindings, checks, signature = {}, {}, [], [tab]
    for frame in page.frames:
        if frame.parent_frame and not frame.frame_element().is_visible():
            continue
        if re.search(r"recaptcha|hcaptcha|challenges\.cloudflare\.com", frame.url.split("?")[0], re.I):
            checks.append("challenge frame")
            continue
        handles = frame.locator(CONTROLS).element_handles()
        data = frame.evaluate(INSPECT, handles)
        if data["challenge"]:
            checks.append("visible challenge")
        if frame is page.main_frame or any(data["controls"]):
            signature.append(data)
        for handle, info in zip(handles, data["controls"]):
            if not info:
                continue
            key = f"f{len(fields) + 1}"
            fields[key] = dict(info["field"], origin=data["origin"])
            bindings[key] = (handle, info)
            if info["field"].get("blocked") == "human check":
                checks.append(key)
    snapshot = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()
    result = {"snapshot": snapshot, "fields": fields, "human_checks": checks,
              "required_missing": [k for k, f in fields.items() if f["missing"]],
              "invalid": [k for k, f in fields.items() if f["invalid"]]}
    return result, bindings


def prepare(field, answer):
    """Validate the entire plan before the first change. Errors must not echo any answers."""
    if field.get("blocked"):
        raise FormError("Blocked control. Check its type in inspect.")
    kind = field["type"]
    if kind == "file":
        if not (isinstance(answer, dict) and set(answer) == {"file"} and isinstance(answer["file"], str)):
            raise FormError("Expected a file object.")
        path = Path(answer["file"]).resolve(strict=True)
        allowed = (Path.cwd() / "cv", Path.cwd() / "letters")
        if (not path.is_file() or not any(root in path.parents for root in allowed)
                or path.suffix.lower() not in {".pdf", ".docx", ".doc", ".txt", ".rtf"}):
            raise FormError("Upload only a document in this campaign's cv/ or letters/.")
        return path
    if kind in ("checkbox", "radio"):
        if type(answer) is not bool or (kind == "radio" and not answer):
            raise FormError("Use true for a radio option or a boolean for a checkbox.")
    elif kind == "select":
        labels = answer if field.get("multiple") and isinstance(answer, list) else [answer]
        options = field["options"]
        if not all(isinstance(s, str) and options.count(s) == 1 for s in labels):
            raise FormError("Provide unique, exact enabled option labels.")
        return sorted(options.index(s) for s in labels)
    elif not isinstance(answer, str):
        raise FormError("Text, number and date controls need strings.")
    return answer


def apply_answer(handle, field, value):
    kind = field["type"]
    if kind == "file":
        handle.set_input_files(str(value), timeout=5000)
    elif kind in ("checkbox", "radio"):
        handle.set_checked(value, timeout=5000)
    elif kind == "select":
        handle.select_option(index=value, timeout=5000)
    else:
        handle.fill(value, timeout=5000)


def matches(handle, value):
    if not handle.evaluate("el => el.isConnected"):
        return False
    if isinstance(value, Path):
        return handle.evaluate("el => Array.from(el.files, f => [f.name, f.size])") == [
            [value.name, value.stat().st_size]]
    if isinstance(value, list):
        return handle.evaluate("el => Array.from(el.selectedOptions, o => o.index)") == value
    if isinstance(value, bool):
        return handle.is_checked() == value
    return handle.input_value() == value


def verify_job(job, worker, values):
    """Check all uploads before typing. Many sites save a file immediately on selection."""
    with track.locked() as box:
        rows = box["rows"]
        track.ensure_active(rows)
        row = track.get(rows, job)
        if row["status"] != "WORKING" or not worker or row["worker"] != worker or track.expired(row):
            raise FormError("Expected a current claim for this application and worker.")
        for path in values:
            if not isinstance(path, Path):
                continue
            relative = path.relative_to(Path.cwd())
            if relative.parts[0] == "letters":
                if relative.parent != Path("letters") or relative.stem != job:
                    raise FormError("Use the letter for the claimed job.")
            else:
                if relative.parent != Path("cv", job) and not (
                        relative.parent == Path("cv") and relative.stem == "original"):
                    raise FormError("Use the claimed job's CV or cv/original.*.")
                track.cv_record(path, job)


def fill(page, tab, plan, job, worker):
    before, bindings = inspect(page, tab)
    if not isinstance(plan, dict) or set(plan) != {"snapshot", "answers"}:
        raise FormError("Plan needs snapshot and answers.")
    if before["snapshot"] != plan["snapshot"]:
        raise FormError("Wrong tab or changed page. Inspect again and rebuild the plan.")
    if before["human_checks"]:
        raise FormError("Human check detected. Route to the owner.")
    answers = plan["answers"]
    if not answers or not isinstance(answers, dict) or not answers.keys() <= bindings.keys():
        raise FormError("Expected a nonempty object mapping current field IDs to answers.")
    values = {k: prepare(before["fields"][k], answer) for k, answer in answers.items()}
    verify_job(job, worker, values.values())
    for key, value in values.items():
        handle, info = bindings[key]
        live = handle.evaluate("el => (" + INSPECT + ")([el])")
        if live["challenge"] or live["controls"][0] != info:
            raise FormError(f"Page changed before {key}. Earlier fields may be filled. Inspect again.")
        apply_answer(handle, info["field"], value)

    result, after = inspect(page, tab)
    result["verified"] = [
        k for k, v in values.items() if k in after and
        bindings[k][0].evaluate("(el, current) => el === current", after[k][0]) and
        matches(bindings[k][0], v)
    ]
    result["mismatch"] = [k for k in values if k not in result["verified"]]
    return result


def unique_keys(items):
    if len(dict(items)) != len(items):
        raise FormError("Duplicate key in plan.")
    return dict(items)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for command in ("inspect", "fill"):
        sub = commands.add_parser(command)
        sub.add_argument("tab", help="exact Chrome target ID from browser.target_id")
        if command == "fill":
            sub.add_argument("--application", required=True, help="claimed tracker ID")
            sub.add_argument("--by", required=True, help="worker holding this claim")
            sub.add_argument("--plan", required=True, help="JSON file or - for stdin")
    args = parser.parse_args()
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        # A stale tab ID after a restart is never a reason to launch Chrome or pick another tab.
        if not browser.cdp_ok():
            raise FormError("Verified Chrome missing. Run browser.py start and check the tab ID.")
        b = pw.chromium.connect_over_cdp(browser.CDP, timeout=15000)
        try:
            page = browser.find_tab(b.contexts[0], args.tab)
            if not page:
                raise FormError("Tab missing. Check your saved target ID.")
            if args.action == "inspect":
                result, _ = inspect(page, args.tab)
            else:
                raw = sys.stdin.read() if args.plan == "-" else Path(args.plan).read_text(encoding="utf-8")
                result = fill(page, args.tab, json.loads(raw, object_pairs_hook=unique_keys), args.application, args.by)
            print(json.dumps(result, ensure_ascii=False))
            return 1 if result.get("mismatch") else 0
        finally:
            b.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except FormError as exc:
        print(json.dumps({"error": str(exc)}))
    except Exception:
        # Playwright exceptions can include typed values, URL tokens and file paths.
        print(json.dumps({"error": "Check the browser, page and plan. A fill may be partial. Inspect again."}))
    sys.exit(1)
