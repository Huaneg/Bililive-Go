#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
B站画质排查工具 —— 一次看清「当前能拿到什么画质、是不是源流、实际码率多少」。

用途：
    B站画质突然变差时，先用它定位原因，不要靠猜。
    能区分三种情况：①Cookie 失效（游客待遇）②非大会员 ③主播没推高画质

用法：
    python scripts/check_quality.py                     # 用默认房间
    python scripts/check_quality.py 21737720 1361615    # 指定房间号

读的是**程序里已保存的 Cookie**（无需另配），并会：
    1. 用 nav 接口确认当前身份（是否登录 / 是否大会员）
    2. 对每个房间列出各档位实际返回的流 + 实测码率
    3. 标出是「源流」还是「转码流」

判读要点（2026-10-21 实测结论）：
    - 源流 = 文件名无后缀（live_xxx.flv），是主播推流的原始画质
    - 转码流后缀：_bluray / _4000 / _2500 / _hevc / _prohevc / _minihevc
    - 只有请求 qn>=25000 时 B站才会把源流放进返回列表
"""
import sys
import time
import json
import urllib.request

API_BASE = 'http://192.168.31.31:8080'
UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36')

TRANSCODED_SUFFIXES = ('_prohevc', '_minihevc', '_hevc', '_2500', '_4000', '_1500',
                       '_bluray', '_hd', '_sd', '_orig')

DEFAULT_ROOMS = [21737720]
TIERS = [(30000, '杜比'), (20000, '4K'), (15000, '2K'), (25000, '原画真彩'), (10000, '原画'), (400, '蓝光')]


def get_cookie():
    with urllib.request.urlopen(f'{API_BASE}/api/config', timeout=10) as r:
        cfg = json.load(r)
    ck = (cfg.get('cookies') or {}).get('live.bilibili.com', '')
    if not ck:
        sys.exit('❌ 程序里没有 B站 Cookie，请先通过浏览器扩展同步')
    return ck


def check_identity(cookie):
    req = urllib.request.Request('https://api.bilibili.com/x/web-interface/nav',
                                 headers={'Cookie': cookie, 'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=15) as r:
        j = json.load(r)
    if j.get('code') != 0:
        return None
    d = j['data']
    return {'uname': d.get('uname'), 'isLogin': d.get('isLogin'), 'vip': d.get('vipStatus') == 1}


def probe(room_id, qn, cookie):
    url = (f'https://api.live.bilibili.com/xlive/web-room/v2/index/getRoomPlayInfo'
           f'?room_id={room_id}&protocol=0,1&format=0,1,2&codec=0,1&qn={qn}'
           f'&platform=web&ptype=8&dolby=5&panorama=1')
    req = urllib.request.Request(url, headers={
        'Cookie': cookie, 'User-Agent': UA,
        'Referer': f'https://live.bilibili.com/{room_id}',
    })
    with urllib.request.urlopen(req, timeout=15) as r:
        j = json.load(r)
    if j.get('code') != 0:
        return None, f"code={j.get('code')}"
    pd = j['data'].get('playurl_info')
    if not pd:
        return None, '未开播'
    out = []
    for s in pd['playurl']['stream']:
        if s.get('protocol_name') != 'http_stream':
            continue
        for f in s.get('format', []):
            if f.get('format_name') != 'flv':
                continue
            for c in f.get('codec', []):
                infos = c.get('url_info') or []
                if not infos:
                    continue
                name = c['base_url'].split('/')[-1].split('?')[0]
                is_src = name.startswith('live_') and not any(x in name for x in TRANSCODED_SUFFIXES)
                out.append({
                    'codec': c['codec_name'], 'current_qn': c.get('current_qn'),
                    'name': name, 'is_source': is_src,
                    'url': infos[0].get('host', '') + c['base_url'] + infos[0].get('extra', ''),
                })
    return out, None


def measure(url, referer, seconds=3.0):
    total, t0 = 0, time.time()
    try:
        req = urllib.request.Request(url, headers={'User-Agent': UA, 'Referer': referer})
        with urllib.request.urlopen(req, timeout=20) as r:
            while time.time() - t0 < seconds:
                b = r.read(65536)
                if not b:
                    break
                total += len(b)
    except Exception as e:
        return None
    el = time.time() - t0
    return total * 8 / el / 1000 if el > 0 else None


def main():
    rooms = [int(x) for x in sys.argv[1:]] if len(sys.argv) > 1 else DEFAULT_ROOMS
    cookie = get_cookie()
    ident = check_identity(cookie)
    if not ident:
        sys.exit('❌ Cookie 无效（nav 请求失败）')
    if not ident['isLogin']:
        sys.exit('❌ Cookie 未登录 —— 游客身份只能拿 720P 转码流')
    print(f"身份：{ident['uname']}   大会员：{'是' if ident['vip'] else '否'}")
    if not ident['vip']:
        print("⚠️  非大会员：4K/2K/杜比 档位会被降级（实测一律降到 10000）")
    print('=' * 88)

    for room in rooms:
        print(f'\n【房间 {room}】')
        seen = set()
        for qn, tname in TIERS:
            streams, err = probe(room, qn, cookie)
            if err:
                print(f'  qn={qn:6d} {tname:5s} → {err}')
                continue
            line = []
            for s in streams:
                key = (s['name'], s['codec'])
                if key in seen:
                    continue
                seen.add(key)
                kbps = measure(s['url'], f'https://live.bilibili.com/{room}')
                tag = '源流' if s['is_source'] else '转码'
                mark = '✅' if s['is_source'] else '  '
                line.append(f"    {mark} {s['codec']:5s} {kbps:7.0f} kbps [{tag}] current={s['current_qn']:6d} {s['name'][:42]}")
            if line:
                print(f'  qn={qn:6d} {tname:5s} 返回：')
                print('\n'.join(line))
        if not seen:
            print('  （未开播或没有 flv 流）')


if __name__ == '__main__':
    main()
