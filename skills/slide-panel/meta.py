#!/usr/bin/env python3
"""Fetch verified facts for a slide panel's header from the public GitHub API.

  python3 meta.py repo  karpathy/autoresearch [--avatar img/karpathy.jpg]
  python3 meta.py user  karpathy --avatar img/karpathy.jpg

Prints JSON: stars (raw + short like "100.3k"), forks, created, license, description,
owner name, and today's date (put the date in the panel's source line, star counts change).
--avatar saves the owner's avatar (github.com/<owner>.png, 160px) to that path.
No token needed (60 requests/hour unauthenticated). Uses only the standard library.
"""
import datetime, json, re, sys, urllib.request


def get(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'slide-panel', 'Accept': 'application/vnd.github+json'})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def short(n):
    if n >= 1_000_000:
        return f'{n/1_000_000:.1f}M'
    if n >= 1000:
        return f'{n/1000:.1f}k'
    return str(n)


def avatar(owner, path):
    req = urllib.request.Request(f'https://github.com/{owner}.png?size=160', headers={'User-Agent': 'slide-panel'})
    with urllib.request.urlopen(req, timeout=30) as r:
        with open(path, 'wb') as f:
            f.write(r.read())
    return path


if __name__ == '__main__':
    if len(sys.argv) < 3 or sys.argv[1] not in ('repo', 'user'):
        print(__doc__); sys.exit(1)
    kind, target = sys.argv[1], sys.argv[2]
    if not re.fullmatch(r'[\w.-]+(/[\w.-]+)?', target):
        sys.exit(f'bad target {target!r}: use owner/repo or a user name')
    av = None
    if '--avatar' in sys.argv:
        i = sys.argv.index('--avatar')
        if i + 1 >= len(sys.argv):
            sys.exit('--avatar needs a file path')
        av = sys.argv[i + 1]
    out = {'checked': datetime.date.today().isoformat()}
    if kind == 'repo':
        d = get(f'https://api.github.com/repos/{target}')
        owner = d['owner']['login']
        out.update(repo=d['full_name'], url=d['html_url'], stars=d['stargazers_count'], stars_short=short(d['stargazers_count']),
                   forks=d['forks_count'], created=d['created_at'][:10], description=d.get('description'),
                   license=(d.get('license') or {}).get('spdx_id'), owner=owner)
    else:
        owner = target
    u = get(f'https://api.github.com/users/{owner}')
    out.update(owner_name=u.get('name') or owner, followers=u.get('followers'))
    if av:
        out['avatar'] = avatar(owner, av)
    print(json.dumps(out, ensure_ascii=False, indent=1))
    if kind == 'repo' and out.get('license') in (None, 'NOASSERTION'):
        print('note: API shows no license; check the README before reusing figures from the repo', file=sys.stderr)
