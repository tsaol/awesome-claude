#!/usr/bin/env python3
"""Render one "slide panel": a web block laid out like a single PPT slide.

Layout (desktop):  header  = avatar · name · link · badge · quote
                   body    = left main figure | right: small figure + 2-4 key points
                   footer  = one source line
On screens < 900px the two columns stack.

Usage:
  python3 panel.py spec.json --out panel.html            # standalone page (for preview / sharing)
  python3 panel.py spec.json --out snippet.html --embed  # only <style> + <div class="sp"> to paste into a page
  python3 panel.py spec.json --out snippet.html --embed --no-style   # only the <div> (page already has the CSS)
  python3 panel.py --css                                 # print the CSS (to put once in a page)

spec.json (all text is HTML-safe already; you may use <b>, <mark>, <a>):
{
  "theme": "dark" | "light",            # optional, default dark
  "layout": "side" | "stack",           # optional. side (default) = two columns; stack = left figure full width,
                                        #   points below in two columns (use when the main figure is a dense screenshot/table)
  "title": "最小的进化循环:autoresearch",  # optional h3 above the panel (standalone only)
  "who": {
    "name": "Andrej Karpathy",
    "avatar": "img/karpathy.jpg",         # optional; round, amber ring
    "link": "https://github.com/karpathy/autoresearch",
    "link_text": "github.com/karpathy/autoresearch",   # optional, defaults to link without https://
    "badge": "★ 100.3k stars",           # optional amber pill
    "quote": "“an AI agent edits train.py …”"          # optional italic line
  },
  "left":  {"img": "img/loop.png", "alt": "…", "caption": "…",         # main figure (caption optional)
            "chips_title": "谱系(2025-05 → 2026-08)",                    # optional row of small boxes under the main figure
            "chips": [["DGM", "自改写 + archive"], ["HGM", "按后代聚合选亲本"]],  # 2-5 boxes: [title, one line]
            "chips_note": "HGM:…"},                                       # optional line under the boxes
  "right": {"img": "img/progress.png", "alt": "…", "caption": "…",      # optional small figure
            "points": [["循环即全部", "想法 → 改 → 测 → 留/撤"], ["No human", "…"], ["护栏即指标", "…"]]},
  "source": "图:左为…;右为…。星标数为 2026-11-19 的数字。"            # optional footer line
}
"""
import argparse, html, json, sys

CSS_DARK = '--sp-bg1:#16202c;--sp-bg2:#111821;--sp-line:#223041;--sp-ink:#e8edf3;--sp-ink2:#b7c2cf;--sp-ink3:#7f8da0;--sp-acc:#ffb020;--sp-link:#4cc2ff;--sp-on-acc:#1a0d00;--sp-head:#fff'
CSS_LIGHT = '--sp-bg1:#ffffff;--sp-bg2:#f6f7f9;--sp-line:#dde3ea;--sp-ink:#1d2733;--sp-ink2:#3d4b5c;--sp-ink3:#6b7a8c;--sp-acc:#c45500;--sp-link:#0a66c2;--sp-on-acc:#fff;--sp-head:#111'

CSS = '''.sp{%(vars)s;background:linear-gradient(180deg,var(--sp-bg1),var(--sp-bg2));border:1px solid var(--sp-line);border-radius:16px;padding:16px 18px;margin:.6em 0 1em;color:var(--sp-ink);font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Microsoft YaHei","Helvetica Neue",sans-serif;line-height:1.6;box-sizing:border-box;overflow-wrap:anywhere}
.sp *{box-sizing:border-box}
.sp a{color:var(--sp-link);text-decoration:none;border-bottom:1px dotted currentColor}
.sp-h{display:flex;gap:14px;align-items:center;margin-bottom:12px}
.sp-ava{width:54px;height:54px;border-radius:50%%;border:2px solid var(--sp-acc);box-shadow:0 0 16px color-mix(in srgb,var(--sp-acc) 30%%,transparent);flex:none;object-fit:cover}
.sp-n{font-weight:700;color:var(--sp-head);font-size:16px;display:flex;flex-wrap:wrap;gap:6px 12px;align-items:center}
.sp-n a{font-family:"SF Mono",ui-monospace,Menlo,Consolas,monospace;font-size:12.5px;font-weight:400}
.sp-badge{font-family:"SF Mono",ui-monospace,Menlo,monospace;font-size:12px;color:var(--sp-on-acc);background:var(--sp-acc);border-radius:999px;padding:1px 10px;font-weight:800}
.sp-q{font-size:13.5px;color:var(--sp-ink3);font-style:italic;margin-top:2px}
.sp-g{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,1fr);gap:16px;align-items:start}
.sp-g.one,.sp-g.stack{grid-template-columns:minmax(0,1fr)}
.sp-g.stack .sp-r{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0 18px}
.sp a.sp-z{border:none;display:block;cursor:zoom-in}
.sp figure{margin:0}
.sp figure img{display:block;width:100%%;height:auto;border-radius:12px;background:#fff;border:1px solid var(--sp-line)}
.sp figcaption{font-size:12.5px;color:var(--sp-ink3);margin-top:4px}
.sp-r{display:flex;flex-direction:column;gap:8px}
.sp-p{display:grid;grid-template-columns:96px minmax(0,1fr);gap:10px;font-size:13.5px;border-top:1px dashed var(--sp-line);padding-top:7px}
.sp-p b{color:var(--sp-acc)}.sp-p span{color:var(--sp-ink2)}
.sp-src{font-size:12px;color:var(--sp-ink3);margin-top:10px}
.sp-l{display:flex;flex-direction:column;gap:8px}
.sp-ct{font-size:13px;font-weight:700;color:var(--sp-acc);margin-top:4px}
.sp-cs{display:grid;grid-template-columns:repeat(auto-fit,minmax(110px,1fr));gap:8px}
.sp-c{border:1px solid var(--sp-line);border-radius:10px;padding:6px 9px;background:color-mix(in srgb,var(--sp-bg2) 70%%,transparent)}
.sp-c b{display:block;color:var(--sp-head);font-size:13.5px}.sp-c span{font-size:12px;color:var(--sp-ink2);line-height:1.45}
.sp-cn{font-size:12.5px;color:var(--sp-ink2)}.sp-cn b{color:var(--sp-acc)}
@media (max-width:900px){.sp-g{grid-template-columns:minmax(0,1fr)}.sp-g.stack .sp-r{grid-template-columns:minmax(0,1fr)}}
@media (max-width:480px){.sp-p{grid-template-columns:minmax(0,1fr);gap:2px}}'''


def css(theme='dark'):
    return CSS % {'vars': CSS_DARK if theme == 'dark' else CSS_LIGHT}


def attr(s):
    return html.escape(s or '', quote=True)


def fig(f):
    """figure; add "zoom": true to make the image a link to itself (open full size)"""
    if not f or not f.get('img'):
        return ''
    cap = f'<figcaption>{f["caption"]}</figcaption>' if f.get('caption') else ''
    img = f'<img src="{attr(f["img"])}" alt="{attr(f.get("alt", ""))}" loading="lazy"/>'
    if f.get('zoom'):
        img = f'<a class="sp-z" href="{attr(f["img"])}" target="_blank" rel="noopener">{img}</a>'
    return f'<figure>{img}{cap}</figure>'


def panel(spec):
    w = spec.get('who') or {}
    head = ''
    if w:
        ava = f'<img class="sp-ava" src="{attr(w["avatar"])}" alt="{attr(w.get("name", ""))} 头像"/>' if w.get('avatar') else ''
        link = ''
        if w.get('link'):
            lt = w.get('link_text') or w['link'].split('://', 1)[-1]
            link = f'<a href="{attr(w["link"])}">{html.escape(lt)}</a>'
        badge = f'<span class="sp-badge">{w["badge"]}</span>' if w.get('badge') else ''
        quote = f'<div class="sp-q">{w["quote"]}</div>' if w.get('quote') else ''
        head = f'<div class="sp-h">{ava}<div><div class="sp-n">{w.get("name", "")} {link} {badge}</div>{quote}</div></div>'
    r = spec.get('right') or {}
    pts = ''.join(f'<div class="sp-p"><b>{a}</b><span>{b}</span></div>' for a, b in r.get('points', []))
    right = (fig(r) + pts)
    L = spec.get('left') or {}
    chips = ''
    if L.get('chips'):
        ct = f'<div class="sp-ct">{L["chips_title"]}</div>' if L.get('chips_title') else ''
        cs = ''.join(f'<div class="sp-c"><b>{a}</b><span>{b}</span></div>' for a, b in L['chips'])
        cn = f'<div class="sp-cn">{L["chips_note"]}</div>' if L.get('chips_note') else ''
        chips = f'{ct}<div class="sp-cs">{cs}</div>{cn}'
    left = f'<div class="sp-l">{fig(L)}{chips}</div>' if chips else fig(L)
    cls = ' stack' if spec.get('layout') == 'stack' else ('' if right else ' one')
    body = f'<div class="sp-g{cls}">{left}' + (f'<div class="sp-r">{right}</div>' if right else '') + '</div>'
    src = f'<div class="sp-src">{spec["source"]}</div>' if spec.get('source') else ''
    return f'<div class="sp">{head}{body}{src}</div>'


def page(spec):
    theme = spec.get('theme', 'dark')
    bg = '#0b1016' if theme == 'dark' else '#eef1f5'
    fg = '#e8edf3' if theme == 'dark' else '#1d2733'
    title = spec.get('title', '')
    h = f'<h3 style="font-size:19px;margin:0 0 10px">{title}</h3>' if title else ''
    return (f'<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"/><meta name="viewport" content="width=device-width, initial-scale=1"/>'
            f'<title>{html.escape(title or "panel")}</title><style>body{{margin:0;padding:28px;background:{bg};color:{fg};font-family:-apple-system,"PingFang SC",sans-serif}}'
            f'.wrap{{max-width:1100px;margin:0 auto}}{css(theme)}</style></head><body><div class="wrap">{h}{panel(spec)}</div></body></html>')


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('spec', nargs='?')
    ap.add_argument('--out')
    ap.add_argument('--embed', action='store_true')
    ap.add_argument('--no-style', action='store_true')
    ap.add_argument('--css', action='store_true', help='print CSS only')
    ap.add_argument('--theme', default=None)
    a = ap.parse_args()
    if a.css:
        print(css(a.theme or 'dark')); sys.exit()
    if not a.spec:
        ap.error('spec.json is required (or use --css)')
    with open(a.spec, encoding='utf-8') as f:
        spec = json.load(f)
    if a.theme:
        spec['theme'] = a.theme
    if a.embed:
        out = ('' if a.no_style else f'<style>{css(spec.get("theme", "dark"))}</style>\n') + panel(spec)
    else:
        out = page(spec)
    if a.out:
        open(a.out, 'w').write(out); print('wrote', a.out, len(out), 'bytes')
    else:
        print(out)
