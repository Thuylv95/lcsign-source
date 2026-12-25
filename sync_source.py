"""Generate the LCSign catalog from explicitly enabled public distribution repositories.

Release metadata is authoritative; apps.json is only a baseline and a source
of existing user-facing descriptions/icons. No IPA downloads or writes to
distribution repositories are performed by this script.
"""
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROOT = Path(__file__).resolve().parent
PUBLIC_URL = 'https://fakeripa-vip.pages.dev'
VERSION = r'[0-9]+(?:\.[0-9]+){0,3}'  # Includes PL Hitachi version "35".
BUILD = VERSION
TAG = re.compile(r'v6-r([1-9][0-9]{0,5})')
REPO = re.compile(r'[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+')
KEY_ASSET = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,150}_Key\.ipa')
PLAIN_ASSET = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,150}\.ipa')
DIGEST = re.compile(r'sha256:[0-9a-fA-F]{64}')
GENERATED_DESCRIPTION = re.compile(r'Bản phát hành R[0-9]+ · Build ' + BUILD)
DISPLAY_FIELDS = ('iconURL', 'developerName', 'subtitle', 'tintColor')
PAGE_SIZE = 100
MAX_PAGES = 20


class NoRedirect(HTTPRedirectHandler):
    """Do not follow repository renames or send credentials to another host."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = build_opener(NoRedirect())


def api_json(path):
    headers = {
        'Accept': 'application/vnd.github+json',
        'User-Agent': 'lcsign-catalog-sync',
    }
    token = os.getenv('GH_TOKEN')
    if token:
        headers['Authorization'] = 'Bearer ' + token
    req = Request('https://api.github.com/' + path, headers=headers)
    for attempt in range(3):
        try:
            with OPENER.open(req, timeout=30) as response:
                return json.load(response)
        except HTTPError as exc:
            if exc.code not in (408, 429, 500, 502, 503, 504) or attempt == 2:
                raise ValueError('GitHub API HTTP ' + str(exc.code)) from None
        except (URLError, TimeoutError):
            if attempt == 2:
                raise ValueError('GitHub API connection failed after 3 attempts') from None
        time.sleep(2 ** attempt)
    raise ValueError('GitHub API unavailable')


def checked_repo(repo):
    if not isinstance(repo, str) or not REPO.fullmatch(repo):
        raise ValueError('Invalid repository name')
    if repo.split('/')[1] in ('.', '..'):
        raise ValueError('Invalid repository name')
    info = api_json('repos/' + repo)
    if (not isinstance(info, dict) or info.get('private') is not False
            or info.get('visibility', 'public') != 'public'):
        raise ValueError('Distribution repository is not public')


def get_releases(repo):
    checked_repo(repo)
    releases = []
    for page in range(1, MAX_PAGES + 1):
        rows = api_json(f'repos/{repo}/releases?per_page={PAGE_SIZE}&page={page}')
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise ValueError('Unexpected GitHub release list')
        if len(rows) > PAGE_SIZE:
            raise ValueError('Unexpected release page size')
        releases.extend(rows)
        if len(rows) < PAGE_SIZE:
            return releases
    # Do not silently select the wrong revision if pagination is incomplete.
    raise ValueError('Release history exceeds scan limit; no catalog change')


def plain_filename(app):
    filename = app['plainAsset']
    if (not isinstance(filename, str) or not PLAIN_ASSET.fullmatch(filename)
            or filename.lower().endswith('_key.ipa')):
        raise ValueError('plainAsset must name a plain .ipa file, e.g. MyApp.ipa')
    return filename


def stable_revision(release):
    tag = release.get('tag_name')
    match = TAG.fullmatch(tag) if isinstance(tag, str) else None
    if (match is None or release.get('draft') is not False
            or release.get('prerelease') is not False):
        return None
    return int(match[1])


def select_release(app, releases):
    """Select highest numeric approved revision, not GitHub's Latest label.

    For a plain IPA, only releases containing the explicitly named asset are
    candidates. This permits a shared repository to hold other releases.
    For keyed apps, an invalid newest stable revision stops deployment rather
    than silently selecting an older IPA.
    """
    filename = plain_filename(app) if 'plainAsset' in app else None
    candidates = []
    for release in releases:
        revision = stable_revision(release)
        if revision is None:
            continue
        if filename is not None:
            assets = release.get('assets')
            if not isinstance(assets, list):
                raise ValueError('Invalid release asset list')
            if not any(a.get('name') == filename for a in assets if isinstance(a, dict)):
                continue
        candidates.append((revision, release))
    if not candidates:
        raise ValueError('No eligible published v6-rN release')
    highest = max(revision for revision, _ in candidates)
    matches = [release for revision, release in candidates if revision == highest]
    if len(matches) != 1:
        raise ValueError('Duplicate highest release revision')
    return matches[0]


def entry(app, release):
    revision = stable_revision(release)
    tag = release.get('tag_name', '')
    title = re.fullmatch(
        r'IPA (' + VERSION + r') \((' + BUILD + r')\) - ' + re.escape(tag),
        release.get('name') or '',
    )
    if revision is None or not title:
        raise ValueError('Release/tag/title does not match the approved format')
    assets = release.get('assets')
    if not isinstance(assets, list) or any(not isinstance(a, dict) for a in assets):
        raise ValueError('Invalid release asset list')
    if 'plainAsset' in app:
        filename = plain_filename(app)
        matches = [a for a in assets if a.get('name') == filename]
    else:
        # originalAsset is historical information only. Select the verified
        # new _Key.ipa from this exact revision regardless of version filename.
        matches = [a for a in assets
                   if isinstance(a.get('name'), str) and KEY_ASSET.fullmatch(a['name'])]
    if len(matches) != 1 or matches[0].get('state') != 'uploaded':
        raise ValueError('Expected exactly one matching uploaded IPA asset')
    asset = matches[0]
    expected = f'https://github.com/{app["repo"]}/releases/download/{tag}/{quote(asset["name"], safe="")}'
    if (asset.get('browser_download_url') != expected
            or type(asset.get('size')) is not int or asset['size'] <= 0):
        raise ValueError('Unexpected download URL or size')
    if not isinstance(asset.get('digest'), str) or not DIGEST.fullmatch(asset['digest']):
        raise ValueError('Missing valid SHA-256 digest metadata')
    date = release.get('published_at') or ''
    if not isinstance(date, str) or not re.fullmatch(
            r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z', date):
        raise ValueError('Missing or invalid publication date')
    datetime.fromisoformat(date.replace('Z', '+00:00'))
    return {
        'name': app['name'],
        'bundleIdentifier': app['bundleIdentifier'],
        'version': title[1],
        'versionDate': date[:10],
        'localizedDescription': f'Bản phát hành R{revision} · Build {title[2]}',
        'downloadURL': asset['browser_download_url'],
        'size': asset['size'],
        'revision': revision,
    }


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def baseline_rows(path):
    """Read display metadata and preserve the current catalog order."""
    source = read_json(path)
    rows = source.get('apps') if isinstance(source, dict) else None
    if not isinstance(rows, list):
        raise ValueError('apps.json must contain an apps array')
    indexed = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('Invalid apps.json entry')
        bundle = row.get('bundleIdentifier')
        if not isinstance(bundle, str) or not bundle or bundle in indexed:
            raise ValueError('Missing or duplicate Bundle ID in apps.json')
        indexed[bundle] = row
    return indexed


def active_apps(path, baseline):
    config = read_json(path)
    if not isinstance(config, list) or any(not isinstance(a, dict) for a in config):
        raise ValueError('catalog.json must contain an array of app objects')
    active = {}
    for app in config:
        if app.get('enabled') is not True:
            continue
        name, bundle, repo = (app.get(k) for k in ('name', 'bundleIdentifier', 'repo'))
        if not all(isinstance(v, str) and v.strip() for v in (name, bundle, repo)):
            raise ValueError('Missing enabled app name, Bundle ID or repository')
        if not REPO.fullmatch(repo):
            raise ValueError(f'Invalid repository: {name}')
        if bundle in active:
            raise ValueError(f'Duplicate enabled Bundle ID: {bundle}')
        if 'plainAsset' in app:
            plain_filename(app)
        active[bundle] = app
    if not active:
        raise ValueError('No enabled applications')
    ordered = [active[key] for key in baseline if key in active]
    ordered.extend(app for key, app in active.items() if key not in baseline)
    return ordered


def custom_description(value):
    if (isinstance(value, str) and value.strip()
            and not GENERATED_DESCRIPTION.fullmatch(value.strip())):
        return value
    return None


def merge_display(item, app, old):
    """Preserve display properties, never reuse stale download metadata."""
    old_revision = old.get('revision')
    if type(old_revision) is int and old_revision > item['revision']:
        raise ValueError(f'Revision would decrease from R{old_revision} to R{item["revision"]}')
    description = (custom_description(app.get('localizedDescription'))
                   or custom_description(old.get('localizedDescription')))
    if description:
        item['localizedDescription'] = description
    for field in DISPLAY_FIELDS:
        value = app.get(field) or old.get(field)
        if value is None or value == '':
            continue
        if not isinstance(value, str):
            raise ValueError(f'Invalid {field}')
        if field == 'iconURL':
            url = urlsplit(value)
            if url.scheme != 'https' or not url.hostname or url.username or url.password:
                raise ValueError('Icon must use a valid HTTPS URL')
        item[field] = value
    return item


def atomic_write(path, text):
    temp = path.with_name(path.name + '.tmp')
    try:
        temp.write_text(text, encoding='utf-8')
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


def main():
    baseline = baseline_rows(ROOT / 'apps.json')
    active = active_apps(ROOT / 'catalog.json', baseline)
    entries, errors = [], []
    for app in active:
        try:
            release = select_release(app, get_releases(app['repo']))
            item = entry(app, release)
            merge_display(item, app, baseline.get(item['bundleIdentifier'], {}))
            entries.append(item)
            print(f'OK: {item["name"]} {item["version"]} R{item["revision"]} ({item["size"]} bytes)')
        except Exception as exc:
            errors.append(app['name'])
            print(f'ERROR: {app["name"]}: {exc}')
    if errors:
        raise SystemExit('Catalog not deployed; failed apps: ' + ', '.join(errors))

    output = {
        'name': 'FAKER IPA VIP',
        'identifier': 'com.fakeripa.vip.source',
        'sourceURL': PUBLIC_URL,
        'apps': entries,
    }
    site = ROOT / 'site'
    site.mkdir(exist_ok=True)
    atomic_write(site / 'apps.json', json.dumps(output, ensure_ascii=False, indent=2) + '\n')
    atomic_write(site / 'index.html', '<!doctype html><html lang="vi"><meta charset="utf-8">'
                 '<title>FAKER IPA VIP</title><a href="apps.json">FAKER IPA VIP</a></html>')
    print(f'Generated catalog with {len(entries)} apps')


if __name__ == '__main__':
    main()
