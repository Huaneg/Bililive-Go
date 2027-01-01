#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""ass_emoji.py —— 让 ASS 支持**彩色 emoji** 的两个底层件

背景（实测结论，2026-10）：
  libass 0.17.5 仍然**不支持任何彩色字体**（COLR/CBDT/COLRv1 全不支持）：
  用 Segoe UI Emoji 渲染，只会画出 COLR 的「底色层」并填成白色。
  但 libass 的矢量绘图 \\p1 **支持逐层上色**，而 COLR v0 字体的每个 emoji
  正好就是「若干单色轮廓图层 + 调色板颜色」——　两者结构完全同构。

  于是：把 COLR 图层拆成 ASS 绘图命令，每个图层一条 Dialogue，
  用相同 \\pos 叠在一起，就能得到真·彩色 emoji。

本模块提供：
  AssEmojiFont  —— 读 COLR v0 字体，把一个 emoji 拆成 [(路径, 颜色标签)]
  TextMetrics   —— 读正文字体的 hmtx，算 libass 实际会用的字形推进量

关键的 libass 行为（已用 ffmpeg 实测标定，PlayRes 必须与视频分辨率一致）：
  · \\p1 绘图坐标是 1:1 脚本像素，**与字号无关**
  · \\an7 + \\pos 时，绘图包围盒的左上角精确落在 pos 上（误差 0）
  · \\an1 + \\pos 时，包围盒左下角精确落在 pos 上
  · 正文字号 fontsize 对应的实际 em = 0.75 × fontsize
  · 单行基线在 \\an1 锚点上方约 round(0.105 × fontsize) 像素
"""
import math
import os

try:
    from fontTools.ttLib import TTFont
    from fontTools.pens.basePen import BasePen
    HAVE_FONTTOOLS = True
except ImportError:                                   # 没装 fontTools 时优雅降级
    HAVE_FONTTOOLS = False


# 常用默认字体位置（按顺序找第一个存在的）
DEFAULT_EMOJI_FONTS = [
    r"C:\Windows\Fonts\seguiemj.ttf",                 # Windows 10/11 Segoe UI Emoji（COLR v0）
    r"C:\Windows\Fonts\Segoe UI Emoji\seguiemj.ttf",
    "/srv/bililive/fonts/seguiemj.ttf",               # NAS 容器挂载目录
    "/usr/share/fonts/truetype/segoe-ui-emoji/seguiemj.ttf",
]

DEFAULT_TEXT_FONTS = [
    r"C:\Windows\Fonts\msyh.ttc",                     # Microsoft YaHei
    "/srv/bililive/fonts/msyh.ttc",
    "/usr/share/fonts/truetype/msttcorefonts/msyh.ttc",
]

# 补缺字体：主字体没有的字形从这里找（只补缺，不覆盖主字体的风格）。
# Win10 的 Segoe UI Emoji v1.29 只到 Emoji 12，缺 🪜🥹🪹 这类新字；
# Win11 的 v1.33 补齐了 🪜，但整体改成了无描边的扁平风格。
# 所以默认做法是「Win10 打底 + Win11 补缺」，不要整个换掉。
_HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_EMOJI_EXTRA = [
    os.path.join(_HERE, "..", "assets", "fonts", "seguiemj-win11.ttf"),
    os.path.join(_HERE, "..", "assets", "fonts", "seguiemj.ttf"),
    "/srv/bililive/fonts/seguiemj-win11.ttf",
]

# 单色兜底字体：彩色字体都没有的字形，用它的轮廓画白色线稿
DEFAULT_MONO_FONTS = [
    os.path.join(_HERE, "..", "assets", "fonts", "NotoEmoji-VF.ttf"),
    os.path.join(_HERE, "..", "assets", "fonts", "NotoEmoji-Regular.ttf"),
    "/usr/share/fonts/truetype/noto/NotoEmoji-Regular.ttf",
]

PLACEHOLDER = "\u3000"          # 全角空格：宽正好 1em，用来占住 emoji 的位置


class _AssPen(BasePen):
    """TrueType 轮廓 → ASS 绘图命令。

    ASS 的 b 命令是三次贝塞尔；TrueType 是二次，需要精确升阶（控制点取 2/3）。
    """

    def __init__(self, glyph_set):
        super().__init__(glyph_set)
        self.cmds = []

    @staticmethod
    def _p(pt):
        return f"{pt[0]:.1f} {pt[1]:.1f}"

    def _moveTo(self, pt):
        self.cmds.append("m " + self._p(pt))

    def _lineTo(self, pt):
        self.cmds.append("l " + self._p(pt))

    def _curveToOne(self, p1, p2, p3):
        self.cmds.append("b " + self._p(p1) + " " + self._p(p2) + " " + self._p(p3))

    def _qCurveToOne(self, p1, p2):
        p0 = self._getCurrentPoint()
        c1 = (p0[0] + 2.0 / 3.0 * (p1[0] - p0[0]), p0[1] + 2.0 / 3.0 * (p1[1] - p0[1]))
        c2 = (p2[0] + 2.0 / 3.0 * (p1[0] - p2[0]), p2[1] + 2.0 / 3.0 * (p1[1] - p2[1]))
        self.cmds.append("b " + self._p(c1) + " " + self._p(c2) + " " + self._p(p2))

    def _closePath(self):
        pass

    def _endPath(self):
        pass


SIMPLIFY_EPS = 0.35      # 路径折线化误差上限（像素）


def _exists(path):
    return os.path.isfile(path)


def _parse_contours(cmds):
    """pen.cmds（每项一条 "m/l/b ..."）→ [[(kind, [(x,y),...]), ...], ...]"""
    contours, cur = [], None
    for cmd in cmds:
        parts = cmd.split()
        kind = parts[0]
        nums = [float(v) for v in parts[1:]]
        pts = list(zip(nums[0::2], nums[1::2]))
        if kind == "m":
            cur = [(kind, pts)]
            contours.append(cur)
        elif cur is not None:
            cur.append((kind, pts))
    return contours


def _flatten(contour, k, x0, step=2.0):
    """一条轮廓 → 像素空间的折线点（三次贝塞尔按误差自适应采样）"""
    pts, cur = [], None
    for kind, p in contour:
        if kind in ("m", "l"):
            cur = ((p[0][0] - x0) * k, -p[0][1] * k)
            pts.append(cur)
        else:
            p1, p2, p3 = [((a - x0) * k, -b * k) for a, b in p]
            seg = abs(p3[0] - cur[0]) + abs(p3[1] - cur[1])
            n = max(4, int(seg / step) + 4)
            for i in range(1, n + 1):
                t = i / n
                mt = 1 - t
                pts.append((
                    mt**3 * cur[0] + 3 * mt * mt * t * p1[0] + 3 * mt * t * t * p2[0] + t**3 * p3[0],
                    mt**3 * cur[1] + 3 * mt * mt * t * p1[1] + 3 * mt * t * t * p2[1] + t**3 * p3[1]))
            cur = p3
    return pts


def _rdp(pts, eps):
    if len(pts) < 3:
        return pts
    a, b = pts[0], pts[-1]
    dx, dy = b[0] - a[0], b[1] - a[1]
    norm = (dx * dx + dy * dy) ** 0.5 or 1e-9
    best, idx = 0.0, 0
    for i in range(1, len(pts) - 1):
        d = abs(dy * (pts[i][0] - a[0]) - dx * (pts[i][1] - a[1])) / norm
        if d > best:
            best, idx = d, i
    if best > eps:
        return _rdp(pts[:idx + 1], eps)[:-1] + _rdp(pts[idx:], eps)
    return [a, b]


def _emit_path(cmds, k, x0, eps=SIMPLIFY_EPS):
    """把字形轮廓转成精简过的 ASS 折线绘图命令。

    字形是按 2048 upem 设计的，缩到 36px 后绝大多数控制点都在 0.35px 以内，
    折线化 + RDP 能砍掉 60~70% 的体积，肉眼无差。
    """
    out = []
    for contour in _parse_contours(cmds):
        pts = _flatten(contour, k, x0)
        if len(pts) < 2:
            continue
        closed = ((pts[0][0] - pts[-1][0]) ** 2 + (pts[0][1] - pts[-1][1]) ** 2) < 1.0
        if closed and len(pts) > 4:
            # 闭合轮廓首尾重合，直接 RDP 会退化，取最远点切成两半
            far, fi = -1.0, 0
            for i, p in enumerate(pts):
                d = (p[0] - pts[0][0]) ** 2 + (p[1] - pts[0][1]) ** 2
                if d > far:
                    far, fi = d, i
            pts = _rdp(pts[:fi + 1], eps)[:-1] + _rdp(pts[fi:], eps)
        else:
            pts = _rdp(pts, eps)
        if len(pts) < 2:
            continue
        seg = [f"m {pts[0][0]:.0f} {pts[0][1]:.0f}"]
        for p in pts[1:]:
            seg.append(f"l {p[0]:.0f} {p[1]:.0f}")
        out.append(" ".join(seg))
    return " ".join(out)


def find_first(paths):
    for p in paths:
        if p and p.lower().endswith((".ttf", ".otf", ".ttc")) and _exists(p):
            return p
    return None


class AssEmojiFont:
    """COLR v0 彩色字体 → ASS 矢量绘图。"""

    def __init__(self, path):
        if not HAVE_FONTTOOLS:
            raise ImportError("需要 fontTools：pip install fonttools")
        self.path = path
        self.font = TTFont(path, fontNumber=0)
        colr = self.font.get("COLR")
        if colr is None:
            raise ValueError(f"{path} 不是彩色字体（没有 COLR 表）")
        if colr.version != 0:
            raise ValueError(
                f"{path} 是 COLR v{colr.version}，本模块只支持 v0"
                "（v1 是分层的图形树，libass 的绘图命令表达不了）")
        self.colr = colr
        self.palette = self.font["CPAL"].palettes[0]
        self.upem = self.font["head"].unitsPerEm
        self.cmap = self.font.getBestCmap()
        self.gs = self.font.getGlyphSet()
        self._cache = {}

    def covers(self, ch):
        """该字符有没有彩色字形。ch 可以是多码位（emoji 序列），只看首码位。"""
        g = self.cmap.get(ord(ch[0]))
        return bool(g and self.colr.ColorLayers.get(g))

    def shapes(self, ch, em_px):
        """把一个 emoji 拆成图层。

        返回 (layers, ymin, ymax)：
          layers = [(path_text, '\\\\c&HBBGGRR&\\\\1a&HAA&')]，从底层到顶层
          ymin/ymax = 相对基线的纵向范围（y 向下为正；ymin 通常为负，即文字上方）
        路径坐标已横向归一到 [0, em_px]，纵向按同一比例缩放且**保持基线为 0**，
        这样把它按基线摆放时，垂直位置与字体自己渲染时一致。
        """
        key = (ch, round(em_px, 2))
        if key in self._cache:
            return self._cache[key]

        gname = self.cmap.get(ord(ch[0]))
        recs = self.colr.ColorLayers.get(gname) if gname else None
        if not recs:
            self._cache[key] = None
            return None

        raw, pts = [], []
        for rec in recs:
            pen = _AssPen(self.gs)
            self.gs[rec.name].draw(pen)
            raw.append((pen.cmds, rec.colorID))
            for cmd in pen.cmds:
                nums = [float(v) for v in cmd.split()[1:]]
                pts += list(zip(nums[0::2], nums[1::2]))
        if not pts:
            self._cache[key] = None
            return None

        x0 = min(p[0] for p in pts)
        span = max(p[0] for p in pts) - x0
        k = em_px / span if span > 0 else em_px / self.upem

        layers = []
        for cmds, cid in raw:
            path = _emit_path(cmds, k, x0)
            if not path:
                continue
            b, g, r, a = self.palette[cid] if cid < len(self.palette) else (0, 0, 0, 255)
            layers.append((path,
                           f"\\c&H{b:02X}{g:02X}{r:02X}&\\1a&H{255 - a:02X}&"))

        ymin = -max(p[1] for p in pts) * k      # 顶部（字符上方，负数）
        ymax = -min(p[1] for p in pts) * k      # 底部（可能略低于基线，正数）
        res = (layers, ymin, ymax)
        self._cache[key] = res
        return res


class MonoEmojiFont:
    """单色 emoji 字体（Noto Emoji 这类）→ 白色矢量线稿。

    用途：彩色字体都没有的字形（比如 Win10/Win11 两版 Segoe 都缺 🥹🪹），
    退回文本让 libass 自己 fallback 只会得到豆腐块 □，所以这里直接把字形轮廓
    转成 ASS 绘图、填成白色——和彩色 emoji 走同一条链路，尺寸和位置都一致。
    """

    WHITE = "\\c&HFFFFFF&\\1a&H00&"

    def __init__(self, path):
        if not HAVE_FONTTOOLS:
            raise ImportError("需要 fontTools：pip install fonttools")
        self.path = path
        self.font = TTFont(path, fontNumber=0)
        if "glyf" not in self.font:
            raise ValueError(f"{path} 没有 glyf 轮廓，画不了线稿")
        self.cmap = self.font.getBestCmap()
        self.upem = self.font["head"].unitsPerEm
        self.gs = self.font.getGlyphSet()
        self.glyf = self.font["glyf"]
        self._cache = {}

    def covers(self, ch):
        g = self.cmap.get(ord(ch[0]))
        if not g:
            return False
        try:
            return getattr(self.glyf[g], "numberOfContours", 0) not in (0, None)
        except KeyError:
            return False

    def shapes(self, ch, em_px):
        """→ ([(path, 白色标签)], ymin, ymax)，与 AssEmojiFont.shapes 同接口。"""
        key = (ch, round(em_px, 2))
        if key in self._cache:
            return self._cache[key]

        gname = self.cmap.get(ord(ch[0]))
        if not gname:
            self._cache[key] = None
            return None
        pen = _AssPen(self.gs)
        self.gs[gname].draw(pen)
        if not pen.cmds:
            self._cache[key] = None
            return None

        pts = []
        for cmd in pen.cmds:
            nums = [float(v) for v in cmd.split()[1:]]
            pts += list(zip(nums[0::2], nums[1::2]))
        if not pts:
            self._cache[key] = None
            return None

        x0 = min(p[0] for p in pts)
        span = max(p[0] for p in pts) - x0
        k = em_px / span if span > 0 else em_px / self.upem
        out = _emit_path(pen.cmds, k, x0)
        ymin = -max(p[1] for p in pts) * k
        ymax = -min(p[1] for p in pts) * k
        if not out:
            self._cache[key] = None
            return None
        res = ([(out, self.WHITE)], ymin, ymax)
        self._cache[key] = res
        return res


class TextMetrics:
    """正文字体的字形推进量（复刻 libass 的算法）。"""

    def __init__(self, path, face_index=0):
        if not HAVE_FONTTOOLS:
            raise ImportError("需要 fontTools：pip install fonttools")
        self.path = path
        self.font = TTFont(path, fontNumber=face_index)
        self.upem = self.font["head"].unitsPerEm
        self.cmap = self.font.getBestCmap()
        self.hmtx = self.font["hmtx"]
        self.family = self.font["name"].getDebugName(1) or ""
        self._cache = {}

    def has(self, ch):
        return ord(ch[0]) in self.cmap

    def advance(self, ch, em_px):
        """像素推进量。libass 是**逐字形向上取整**（实测中文字abcABC = Σceil）。"""
        key = (ch, round(em_px, 2))
        if key in self._cache:
            return self._cache[key]
        g = self.cmap.get(ord(ch))
        if g is None:
            v = int(math.ceil(em_px))
        else:
            v = int(math.ceil(self.hmtx[g][0] * em_px / self.upem))
        self._cache[key] = v
        return v


def em_px_of(font_size):
    """ASS 的 fontsize 不是像素：实测 1em = 0.75 × fontsize。"""
    return font_size * 0.75


def baseline_offset(font_size):
    """\\an1 锚点到基线的高度（像素），实测 ≈ 0.105 × fontsize。"""
    return int(round(font_size * 0.105))
