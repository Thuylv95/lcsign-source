"""Build a public catalog from explicitly enabled, authorized distribution repositories."""
import json
import os
import re
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent
PUBLIC_URL = 'https://fakeripa-vip.pages.dev'
VERSION = r'[0-9]+(?:\.[0-9]+){1,3}'
BUILD = r'[0-9]+(?:\.[0-9]+){0,3}'

def get_release(repo):
    headers = {'Accept': 'application/vnd.github+json', 'User-Agent': 'lcsign-catalog-sync'}
    if os.getenv('GH_TOKEN'):
        headers['Authorization'] = 'Bearer ' + os.environ['GH_TOKEN']
    req = Request('https://api.github.com/repos/' + repo + '/releases/latest', headers=headers)
    with urlopen(req, timeout=30) as response:
        return json.load(response)

def entry(app, release):
    tag = release.get('tag_name', '')
    rev = re.fullmatch(r'v6-r([1-9][0-9]{0,5})', tag)
    title = re.fullmatch(r'IPA (' + VERSION + r') \((' + BUILD + r')\) - ' + re.escape(tag), release.get('name') or '')
    if not rev or not title or release.get('draft') is not False or release.get('prerelease') is not False:
        raise ValueError('Release/tag/title does not match the approved format')
    # A plain IPA is selected only when this entry explicitly names the asset.
    # Do not change the default selection of existing applications.
    if 'plainAsset' in app:
        filename = app['plainAsset']
        if (not isinstance(filename, str)
                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,150}\.ipa', filename)
                or filename.lower().endswith('_key.ipa')):
            raise ValueError('plainAsset must name a plain .ipa file, e.g. MyApp.ipa')
        assets = [a for a in release.get('assets', [])
                  if a.get('name') == filename and a.get('state') == 'uploaded']
    else:
        assets = [a for a in release.get('assets', [])
                  if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,150}_Key\.ipa', a.get('name',''))
                  and a.get('state') == 'uploaded']
    if len(assets) != 1:
        raise ValueError('Expected exactly one uploaded IPA asset')
    asset = assets[0]
    expected = f'https://github.com/{app["repo"]}/releases/download/{tag}/{quote(asset["name"], safe="")} '
    if asset.get('browser_download_url') != expected.strip() or type(asset.get('size')) is not int or asset['size'] <= 0:
        raise ValueError('Unexpected download URL or size')
    if not re.fullmatch(r'sha256:[0-9a-fA-F]{64}', asset.get('digest') or ''):
        raise ValueError('Missing valid SHA-256 digest metadata')
    date = release.get('published_at') or ''
    if not re.match(r'^\d{4}-\d{2}-\d{2}T', date):
        raise ValueError('Missing publication date')
    result = {'name': app['name'], 'bundleIdentifier': app['bundleIdentifier'], 'version': title[1], 'versionDate': date[:10], 'localizedDescription': f'Bản phát hành R{rev[1]} · Build {title[2]}', 'downloadURL': asset['browser_download_url'], 'size': asset['size'], 'revision': int(rev[1])}
    if app.get('iconURL'):
        if not app['iconURL'].startswith('https://'):
            raise ValueError('Icon must use HTTPS')
        result['iconURL'] = app['iconURL']
    return result

def custom_descriptions(path):
    """Only import hand-written descriptions. Keep release data authoritative."""
    if not path.is_file():
        return {}
    source = json.loads(path.read_text(encoding='utf-8-sig'))
    rows = source.get('apps') if isinstance(source, dict) else None
    if not isinstance(rows, list):
        raise ValueError('apps.json must have an apps array')
    custom = {}
    for row in rows:
        bundle = row.get('bundleIdentifier')
        text = row.get('localizedDescription')
        if not bundle or not isinstance(text, str) or not text.strip():
            continue
        text = text.strip()
        # Older apps.json files contain generated release labels. Refresh those
        # from the current release even when the stored revision is out of date.
        if re.fullmatch(r'Bản phát hành R[0-9]+ · Build ' + BUILD, text):
            continue
        if bundle in custom:
            raise ValueError(f'Duplicate custom description in apps.json for {bundle}')
        custom[bundle] = text
    return custom

def main():
    descriptions = custom_descriptions(ROOT/'apps.json')
    config = json.loads((ROOT/'catalog.json').read_text(encoding='utf-8'))
    active = [a for a in config if a.get('enabled') is True]
    if not active or len({a['bundleIdentifier'] for a in active}) != len(active):
        raise SystemExit('No enabled app or duplicate Bundle ID')
    entries = []
    errors = []
    for app in active:
        try:
            item = entry(app, get_release(app['repo']))
            bundle = item['bundleIdentifier']
            if bundle in descriptions:
                item['localizedDescription'] = descriptions[bundle]
            entries.append(item)
            print(f"OK: {item['name']} {item['version']} R{item['revision']} ({item['size']} bytes)")
        except Exception as e:
            errors.append(app['name'])
            print(f"ERROR: {app['name']}: {e}")
    if errors:
        raise SystemExit('Catalog not deployed; failed apps: ' + ', '.join(errors))
    output = {'name':'FAKER IPA VIP','identifier':'com.fakeripa.vip.source','sourceURL':PUBLIC_URL,'apps':entries}
    site = ROOT/'site'
    site.mkdir(exist_ok=True)
    (site/'apps.json').write_text(json.dumps(output,ensure_ascii=False,indent=2)+'\n', encoding='utf-8')
    (site/'index.html').write_text('<!doctype html><html lang="vi"><meta charset="utf-8"><title>FAKER IPA VIP</title><a href="apps.json">FAKER IPA VIP</a></html>', encoding='utf-8')
    print(f'Generated catalog with {len(entries)} apps')

if __name__ == '__main__':
    main()
