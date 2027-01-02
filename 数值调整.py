#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RO-Survivors 数值调整工具
=========================
在游戏打包产物（build/*.js）上安全、可重复地修改：

  1) 升级所得【属性点】：初始点数 + 递增公式 (floor(lv / D) + B) × M
  2) 【技能 / 天赋点】：每职业等级所得点数 N（天赋池、转职结算同步放大）
  3) 【经验倍率】：局内战斗经验 / 局外角色经验 / 职业经验，三个独立倍率
  4) 【金钱倍率】：掉落金钱 + 全局 Zeny 收入（技能偷钱、贪婪一击等）
  5) 【料理/肉掉落倍率】（可选）

用法（在本目录下执行，需 python3）：
  python 数值调整.py                             【直接双击/无参数运行】直观显示全部改动
  python 数值调整.py show                        查看当前生效数值（同上）
  python 数值调整.py restore                     【游戏更新后文件被还原】一键把下面所有改动重新刷回来
  python 数值调整.py scan                        逐个挂钩扫描命中情况（诊断）
  python 数值调整.py set --stat-mult 2 --talent 5 --exp-base 3 --zeny 2
  python 数值调整.py save                        把当前数值导出成 数值配置.json
  python 数值调整.py apply                       应用同目录 数值配置.json（也可指定别的路径）
  python 数值调整.py reset                       恢复官方默认数值（清空全部改动）
  上述写操作均可加 --dry-run（只预览）；--build 可指定别的 build 目录

本脚本就是"全部改动的汇总清单"。想改哪些直接 set 即可，改完会同步写进内置预设之外，
再执行一次  python 数值调整.py restore  即把这些目标值固化为一键恢复基准。
若你只用命令行 set，也可直接把想要的值写进脚本顶部 MY_PRESET 再跑 restore。

改数值有两条路，任选一条：
  直接命令行：  python 数值调整.py set --zeny 2 --exp-base 3
  改配置文件：  python 数值调整.py save → 编辑 数值配置.json → python 数值调整.py apply

要点：
  * 替换全部幂等：同一配置重复执行结果一致，不会叠加。
  * 写盘前自动整份备份到  数值备份/<时间戳>/ ，并做 node 语法校验，校验不过不落盘。
  * 绝不改 XK 职业等级上限常量（它兼任等级上限，改它会让人升不满级）。
  * 同步改写 5 种语言的界面说明文案，避免文字和实际数值不一致。
"""

import argparse
import glob
import json
import os
import re
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_BUILD = os.path.join(HERE, "ro-survivors-frontend-2026-12-02", "build")
BACKUP_ROOT = os.path.join(HERE, "数值备份")
TEMPLATE_PATH = os.path.join(HERE, "数值配置.json")

SL = "soul_linker-JI7_ZzFw.js"
MAIN = "main-B5fPZH1M.js"
TAL = "talents-C3qgea03.js"

# 官方默认数值（reset 即恢复这套）
OFFICIAL = {
    "statPoints": {"initial": 48, "perLevelBase": 3, "perLevelDivisor": 5, "multiplier": 1},
    "talentPointsPerJobLevel": 1,
    "exp": {"run": 1, "base": 1, "job": 1},
    "zeny": {"drop": 1, "total": 1},
    "drop": {"meat": 1},
    # "official" = 保留官方限制；"unlocked" = 转职后所有专精天赋全放开
    "talentLimits": "official",
}

# 你这台机子上「想要的最终数值」——restore 就是把它刷回游戏。
# 游戏更新把 build/*.js 覆盖回官方后，只要跑：python 数值调整.py restore  即可全部恢复。
# 以后用 set 改了数值后，把新值同步填到这里，restore 才会按最新目标恢复。
MY_PRESET = {
    "statPoints": {"initial": 96, "perLevelBase": 3, "perLevelDivisor": 5, "multiplier": 3},
    "talentPointsPerJobLevel": 5,
    "exp": {"run": 10, "base": 10, "job": 10},
    "zeny": {"drop": 10, "total": 10},
    "drop": {"meat": 10},
    "talentLimits": "unlocked",
}

POOL = {1: 50, 2: 50, 3: 70}   # 代码里的天赋池基数（= 职业等级上限，本脚本不动它）

WORDS = {
    "es": {1: "uno", 2: "dos", 3: "tres", 4: "cuatro", 5: "cinco", 6: "seis", 7: "siete",
           8: "ocho", 9: "nueve", 10: "diez", 12: "doce", 15: "quince", 20: "veinte",
           25: "veinticinco", 50: "cincuenta"},
    "en": {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven",
           8: "eight", 9: "nine", 10: "ten", 12: "twelve", 15: "fifteen", 20: "twenty",
           25: "twenty-five", 50: "fifty"},
    "pt": {1: "um", 2: "dois", 3: "três", 4: "quatro", 5: "cinco", 6: "seis", 7: "sete",
           8: "oito", 9: "nove", 10: "dez", 12: "doze", 15: "quinze", 20: "vinte",
           25: "vinte e cinco", 50: "cinquenta"},
    "zh": {1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六", 7: "七", 8: "八", 9: "九",
           10: "十", 12: "十二", 15: "十五", 20: "二十", 25: "二十五", 50: "五十"},
    "ja": {1: "1", 2: "2", 3: "3", 4: "4", 5: "5", 6: "6", 7: "7", 8: "8", 9: "9",
           10: "10", 12: "12", 15: "15", 20: "20", 25: "25", 50: "50"},
}


def _alt(lang):
    """数量词候选（含阿拉伯数字），用于反向匹配已被改过的文案。"""
    return "|".join(sorted([str(v) for v in WORDS[lang].values()] +
                           [str(k) for k in WORDS[lang]], key=len, reverse=True))


def fmt(x):
    x = num(x)
    return str(int(x)) if float(x).is_integer() else repr(x)


def num(x):
    return float(x) if isinstance(x, str) else x


HOOKS = []


def hook(name, file, pattern, build, expect=1, kind="core", read=None, note="", group=""):
    HOOKS.append(dict(name=name, file=file, re=re.compile(pattern), build=build,
                      expect=expect, kind=kind, read=read, note=note, group=group))


# ============================================================ 1. 属性点
hook("属性点·创建角色初始点数", SL,
     r"const nU=\d+,rU=\d+,iU=\d+;",
     lambda c: "const nU=1,rU=99,iU=%s;" % fmt(c["statPoints"]["initial"]),
     read=lambda s: int(re.search(r"iU=(\d+)", s).group(1)),
     note="官方 48；一次性赠送，不吃升级倍率")

hook("属性点·每级公式 (floor(lv/D)+B)×M", SL,
     r"function dU\(t\)\{[^{}]*\}",
     lambda c: "function dU(t){let e=iU;for(let a=1;a<t;a++)e+=%s;return e}" % (
         ("Math.floor(a/%s)+%s" % (fmt(c["statPoints"]["perLevelDivisor"]),
                                   fmt(c["statPoints"]["perLevelBase"])))
         if num(c["statPoints"]["multiplier"]) == 1 else
         "(Math.floor(a/%s)+%s)*%s" % (fmt(c["statPoints"]["perLevelDivisor"]),
                                       fmt(c["statPoints"]["perLevelBase"]),
                                       fmt(c["statPoints"]["multiplier"]))),
     note="官方每级 floor(lv/5)+3；M=2 即每级翻倍"),

# ============================================================ 2. 技能/天赋点
hook("技能点·结算显示 DQ", SL,
     r"function DQ\(t\)\{[^{}]*\}",
     lambda c: ("function DQ(t){return t}" if num(c["talentPointsPerJobLevel"]) == 1
                else "function DQ(t){return %s*t}" % fmt(c["talentPointsPerJobLevel"])),
     read=lambda s: 1 if s == "function DQ(t){return t}"
     else float(re.search(r"return ([\d.]+)\*t", s).group(1)),
     note="官方每职业等级 1 点")

hook("技能点·天赋池余额 t5", SL,
     r"function t5\(t,e,a=t\)\{[^{}]*\}",
     lambda c: ("function t5(t,e,a=t){return a===t?%se:Wd(t).includes(a)?%sXK[$n(a).rank??1]:0}"
                % (("" if num(c["talentPointsPerJobLevel"]) == 1
                    else fmt(c["talentPointsPerJobLevel"]) + "*"),
                   ("" if num(c["talentPointsPerJobLevel"]) == 1
                    else fmt(c["talentPointsPerJobLevel"]) + "*"))),
     read=lambda s: 1 if "?e:" in s else float(re.search(r"\?([\d.]+)\*e:", s).group(1)),
     note="必须与 DQ 同步，否则转职时旧职业天赋会被误判超支而清空")

# ============================================================ 3. 经验
hook("经验·局内战斗经验 gainExp", MAIN,
     r"gainExp\(e\)\{this\.exp\+=e\*(?:[\d.]+\*)?\(",
     lambda c: "gainExp(e){this.exp+=e*%s(" % (
         "" if num(c["exp"]["run"]) == 1 else fmt(c["exp"]["run"]) + "*"),
     read=lambda s: 1 if s.endswith("e*(") else float(re.search(r"e\*([\d.]+)\*\(", s).group(1)),
     note="战斗里升级选卡的节奏")

# 上游后续版本在 kill(e,t){ 与 const s 之间插入了注释，故只锚定唯一的赋值语句
hook("经验·局外角色经验（属性点来源）", MAIN,
     r"const s=t\*(?:[\d.]+\*)?this\.baseMult\*",
     lambda c: "const s=t*%sthis.baseMult*" % (
         "" if num(c["exp"]["base"]) == 1 else fmt(c["exp"]["base"]) + "*"),
     read=lambda s: 1 if "t*this" in s else float(re.search(r"t\*([\d.]+)\*this", s).group(1)),
     note="↑ 决定属性点来得多快")

hook("经验·职业经验（技能点来源）", MAIN,
     r"o=s\*NL\*(?:[\d.]+\*)?this\.jobMult\*",
     lambda c: "o=s*NL*%sthis.jobMult*" % (
         "" if num(c["exp"]["job"]) == 1 else fmt(c["exp"]["job"]) + "*"),
     read=lambda s: 1 if "NL*this" in s else float(re.search(r"NL\*([\d.]+)\*this", s).group(1)),
     note="↑ 决定技能/天赋点来得多快")

# ============================================================ 4. 金钱
hook("金钱·掉落金钱入账", MAIN,
     r'case"zeny":this\.zeny\+=(?:e\.value|Math\.round\(e\.value(?:\*[\d.]+)?\)),',
     lambda c: 'case"zeny":this.zeny+=e.value,' if num(c["zeny"]["drop"]) == 1
     else 'case"zeny":this.zeny+=Math.round(e.value*%s),' % fmt(c["zeny"]["drop"]),
     read=lambda s: 1 if s == 'case"zeny":this.zeny+=e.value,' else
     (float(re.search(r"e\.value\*([\d.]+)\)", s).group(1))
      if re.search(r"e\.value\*([\d.]+)\)", s) else 1),
     note="怪物掉的钱袋，拾取入账")

hook("金钱·全局 Zeny 基准 zenyMult", SL,
     r"zenyMult:[\d.]+,stunChance:",
     lambda c: "zenyMult:%s,stunChance:" % fmt(c["zeny"]["total"]),
     read=lambda s: float(re.search(r"zenyMult:([\d.]+)", s).group(1)),
     note="所有走 zenyMult 的收入（偷钱、贪婪一击等）；面板会同步显示 +xx%")

# ============================================================ 5. 掉落
hook("掉落·料理/肉倍率 potionDropMult", SL,
     r"potionMult:[\d.]+,potionDropMult:[\d.]+,bossUndeadMult:",
     lambda c: "potionMult:1,potionDropMult:%s,bossUndeadMult:" % fmt(c["drop"]["meat"]),
     read=lambda s: float(re.search(r"potionDropMult:([\d.]+)", s).group(1)),
     note="回血料理掉量（面板显示 +xx%）")

# ============================================================ 5.5 专精/天赋全解锁
# talentLimits="official" → 保持官方判定；"unlocked" → 转职后所有专精天赋都能点。
# 官方限制共四类：① 专精分支锁 UK ② 行点数门槛 o5 ③ 前置天赋 K1 ④ 路径互斥 WK
# 另加：读档清理 HI（会删掉跨专精天赋，必须一起关，否则点完重进就被清空）、
#       未选专精禁用 A1、非本专精整列灰锁、两处 tooltip 提示、存档码跨专精拒绝。
def _lim(c):
    return str(c.get("talentLimits", "official")).lower() in ("unlocked", "unlock", "true", "on")


def _pair(name, file, pattern, off, on, **kw):
    """注册一个"官方↔解锁"二选一挂钩；两个分支都能匹配当前文件，故可反复切换。"""
    hook(name, file, pattern, lambda c: (on if _lim(c) else off), **kw)


_pair("解锁·专精分支锁 UK", SL,
      r"function UK\(t,e\)\{(?:[^{}]|\{[^{}]*\})*\}",
      "function UK(t,e){\n  if(t.advanced)return Array.isArray(e)&&e.includes(t.id);\n"
      "  return ($n(t.job).rank??1)<2 || e===void 0 || (Array.isArray(e) ? e.includes(t.branch) : e===t.branch);\n}",
      "function UK(t,e){return!0}",
      read=lambda s: "unlocked" if "return!0" in s else "official",
      note="官方：二转后只能点所选的那一支专精")

_pair("解锁·天赋行点数门槛 o5", SL,
      r"function o5\(t,e\)\{(?:[^{}]|\{[^{}]*\})*\}",
      "function o5(t,e){if(t.advanced)return true;return e5(t.job,t.branch,e)-n5(t,e)>=talentRowRequirement(t.job,t.branch,t.row)}",
      "function o5(t,e){return!0}",
      note="官方：点某行要先在该分支累计投够点数")

_pair("解锁·天赋前置要求 K1", SL,
      r"function K1\(t,e\)\{(?:[^{}]|\{[^{}]*\})*\}",
      "function K1(t,e){return VK(t).every(a=>{var o;return(e[a]??0)>=(((o=Js[a])==null?void 0:o.maxRank)??0)})}",
      "function K1(t,e){return!0}",
      note="官方：天赋带 req/req2，前置不点满就锁着")

_pair("解锁·天赋路径互斥 WK", SL,
      r"function WK\(t,e\)\{(?:[^{}]|\{[^{}]*\})*\}",
      'function WK(t,e){if(!t.path)return null;const a=t.path.slice(0,t.path.lastIndexOf("."));for(const o of gm(t.job))if(!(o.branch!==t.branch||!o.path||o.path===t.path||(e[o.id]??0)<=0)&&o.path.slice(0,o.path.lastIndexOf("."))===a)return o.path;return null}',
      "function WK(t,e){return null}",
      note="官方：同一 skill 的两条路线只能走一条")

_pair("解锁·读档清理精通天赋 HI", MAIN,
      r"if \((?:!advanced\.has\(talent\) \|\| )?!Number\.isInteger\(a\.talents\[id\]\)\) delete a\.talents\[id\];",
      "if (!advanced.has(talent) || !Number.isInteger(a.talents[id])) delete a.talents[id];",
      "if (!Number.isInteger(a.talents[id])) delete a.talents[id];",
      note="必关项：否则切专精/重进页面会删掉其他分支已点的精通天赋")

_pair("解锁·读档清理跨专精天赋 HI", MAIN,
      r"\} else if \((?:talent\?\.job === a\.job && !chosen\.includes\(talent\.branch\)|false)\) delete a\.talents\[id\];",
      "} else if (talent?.job === a.job && !chosen.includes(talent.branch)) delete a.talents[id];",
      "} else if (false) delete a.talents[id];",
      note="必关项：否则切专精/重进页面会删掉其他分支已点的天赋")

_pair("解锁·未选专精时禁用加点 A1", MAIN,
      r"function A1\(a\)\{return(?: specializationLimit\(a\)>0&&chosenSpecializations\(a\)\.length===0|!1)\}",
      "function A1(a){return specializationLimit(a)>0&&chosenSpecializations(a).length===0}",
      "function A1(a){return!1}",
      note="不选专精也允许自由点三系")

_pair("解锁·非本专精整列灰锁", MAIN,
      r"v=specializationTree&&(?:chosen\.length>0&&!chosen\.includes\(l\)&&!o|!1),",
      "v=specializationTree&&chosen.length>0&&!chosen.includes(l)&&!o,",
      "v=specializationTree&&!1,",
      note="另两系不再显示🔒置灰")

_pair("解锁·悬停『不是你的专精』提示", MAIN,
      r"\$\{(?:ownSpec&&e\.job===a\.job&&chosenSpecializations\(a\)\.length>0&&!chosenSpecializations\(a\)\.includes\(e\.branch\)&&!canChooseSpecialization\(a,e\.branch\)|!1)\?",
      "${ownSpec&&e.job===a.job&&chosenSpecializations(a).length>0&&!chosenSpecializations(a).includes(e.branch)&&!canChooseSpecialization(a,e.branch)?",
      "${!1?",
      kind="text", note="红字说明随之消失")

_pair("解锁·悬停『前置未点满』提示", MAIN,
      r"\.filter\(i=>(?:i&&\(a\.talents\[i\.id\]\?\?0\)<i\.maxRank|!1)\)",
      ".filter(i=>i&&(a.talents[i.id]??0)<i.maxRank)",
      ".filter(i=>!1)",
      kind="text", note="不再列出还没点满的前置天赋")

# 上游 2.14.0 把存档码专精校验抽进 presetSpecializations()，
# 两个版本形态互斥，归入同一组：组内必须恰好命中一条，否则中止保护数值。
_pair("解锁·存档码跨专精被整份拒绝（旧版 ≤2.10）", MAIN,
      r"const mismatch = (?:n|false) &&",
      "const mismatch = n &&",
      "const mismatch = false &&",
      group="存档码跨专精拒绝",
      note="导入他人存档码时不再因专精不同而拒绝")

_pair("解锁·存档码跨专精被整份拒绝（新版 ≥2.14）", MAIN,
      r"if \((?:!isStandaloneGame\(\)|false) && current\.length && current\[0\] !== saved\[0\]\) return null;",
      "if (!isStandaloneGame() && current.length && current[0] !== saved[0]) return null;",
      "if (false && current.length && current[0] !== saved[0]) return null;",
      group="存档码跨专精拒绝",
      note="导入他人存档码时不再因专精不同而拒绝")


# ============================================================ 6. 界面文案（跟随数值）
LAB = {"es": "nivel", "en": "level", "zh": "等級", "pt": "nível", "ja": "レベル"}


def _floor_text(lang):
    def b(c):
        s = c["statPoints"]
        core = "floor(%s / %s) + %s" % (LAB[lang], fmt(s["perLevelDivisor"]),
                                        fmt(s["perLevelBase"]))
        return "<b>%s</b>" % (core if num(s["multiplier"]) == 1
                              else "(%s) × %s" % (core, fmt(s["multiplier"])))
    return b


for _lang in ("es", "en", "zh", "pt", "ja"):
    hook("文案·加点公式[%s]" % _lang, MAIN,
         r"<b>\(?floor\(%s / \d+\) \+ \d+\)?(?: × [\d.]+)?</b>" % re.escape(LAB[_lang]),
         _floor_text(_lang), kind="text",
         note="Wiki 里写死的公式文字")


def _talent_text(lang):
    def b(c):
        n = num(c["talentPointsPerJobLevel"])
        pool = POOL[1] * n
        w = WORDS[lang].get(int(n), fmt(n)) if float(n).is_integer() else fmt(n)
        return {"es": "%s puntos de talento (%s por cada Job Lv)" % (fmt(pool), w),
                "en": "%s talent points (%s per Job Lv)" % (fmt(pool), w),
                "pt": "%s pontos de talento (%s por Nv de Classe)" % (fmt(pool), w),
                "zh": "%s 天賦點數（每職業等級%s點）" % (fmt(pool), w),
                "ja": "タレントポイント%s（ジョブLv 1ごとに%s）" % (fmt(pool), w)}[lang]
    return b


_T_PAT = {
    "es": r"\d+ puntos de talento \((?:%s) por cada Job Lv\)" % _alt("es"),
    "en": r"\d+ talent points \((?:%s) per Job Lv\)" % _alt("en"),
    "pt": r"\d+ pontos de talento \((?:%s) por Nv de Classe\)" % _alt("pt"),
    "zh": r"\d+ 天賦點數（每職業等級(?:[一二三四五六七八九十]+|\d+)點）",
    "ja": r"タレントポイント\d+（ジョブLv \d+ごとに(?:[一二三四五六七八九十]+|\d+)）",
}
for _lang, _pat in _T_PAT.items():
    for _f, _e in ((SL, 1), (TAL, 0)):
        hook("文案·天赋池说明[%s]" % _lang, _f, _pat, _talent_text(_lang),
             expect=_e, kind="text", note="职业/天赋页主说明")


def _tree_text(which, lang):
    def b(c):
        p = fmt(int(POOL[1] * num(c["talentPointsPerJobLevel"])))
        return {("tree", "es"): "conserva (%s puntos)" % p,
                ("tree", "en"): "keeps its tree (%s points)" % p,
                ("tree", "pt"): "mantém (%s pontos)" % p,
                ("tree", "zh"): "天賦樹（%s 點）" % p,
                ("tree", "ja"): "ツリー（%sポイント）" % p,
                ("spend", "es"): "pones en ella sus %s puntos" % p,
                ("spend", "en"): "spend its %s points" % p,
                ("spend", "pt"): "põe nele os %s pontos" % p,
                ("spend", "zh"): "投入 %s 點" % p,
                ("spend", "ja"): "そこに%sポイント" % p}[(which, lang)]
    return b


_TREE_PAT = {
    "es": [r"conserva \(\d+ puntos\)", r"pones en ella sus \d+ puntos"],
    "en": [r"keeps its tree \(\d+ points\)", r"spend its \d+ points"],
    "pt": [r"mant[ée]m \(\d+ pontos\)", r"p[õo]e nele os \d+ pontos"],
    "zh": [r"天賦樹（\d+ 點）", r"投入 \d+ 點"],
    "ja": [r"ツリー（\d+ポイント）", r"そこに\d+ポイント"],
}
for _lang, _pats in _TREE_PAT.items():
    for _i, _pat in enumerate(_pats):
        for _f, _e in ((SL, 1), (TAL, 0)):
            hook("文案·一转树点数[%s/%s]" % (_lang, "tree" if _i == 0 else "spend"),
                 _f, _pat, _tree_text("tree" if _i == 0 else "spend", _lang),
                 expect=_e, kind="text", note="随一转池同步")


# ============================================================ 引擎
def read_text(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    if raw.startswith(b"\xef\xbb\xbf"):
        raise SystemExit("该文件带 BOM，与预期不符，终止：%s" % path)
    return raw.decode("utf-8")


def write_text(path, s):
    with open(path, "wb") as fh:
        fh.write(s.encode("utf-8"))


def merge(dst, src):
    for k, v in (src or {}).items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            merge(dst[k], v)
        elif v is not None:
            dst[k] = v
    return dst


RESOLVE = {"dir": None, "names": {}}


def resolve_build(build_dir):
    """兼容游戏更新后 build 目录名/文件名（含 hash）变动：自动重新定位核心文件。"""
    d = build_dir
    if not os.path.isdir(d):
        cands = []
        if os.path.isdir(HERE):
            for e in sorted(os.listdir(HERE)):
                sub = os.path.join(HERE, e, "build")
                if e.startswith("ro-survivors-frontend") and os.path.isdir(sub) \
                        and glob.glob(os.path.join(sub, "main-*.js")):
                    cands.append(sub)
        if len(cands) == 1:
            d = cands[0]
    names = {}
    for logical in (SL, MAIN, TAL):
        prefix = logical.split("-")[0]
        if os.path.exists(os.path.join(d, logical)):
            names[logical] = logical
        else:
            hits = sorted(os.path.basename(x)
                          for x in glob.glob(os.path.join(d, prefix + "-*.js")))
            names[logical] = hits[0] if len(hits) == 1 else logical
    RESOLVE["dir"] = d
    RESOLVE["names"] = names
    return d, names


def load_build(build_dir):
    d, names = resolve_build(build_dir)
    out = {}
    for logical in (SL, MAIN, TAL):
        p = os.path.join(d, names[logical])
        if os.path.exists(p):
            out[logical] = read_text(p)
    if SL not in out or MAIN not in out:
        raise SystemExit("在 %s 找不到核心文件（soul_linker / main），请用 --build 指定正确目录。" % d)
    return out


def run_hooks(contents, cfg, verbose=True):
    report, fatal, out = [], False, dict(contents)
    # 二选一挂钩组：跨版本互斥形态，组内合计必须恰好命中 expect 次
    group_hits = {}
    for h in HOOKS:
        if not h["group"]:
            continue
        text = contents.get(h["file"])
        if text is not None:
            group_hits[h["group"]] = group_hits.get(h["group"], 0) + len(h["re"].findall(text))
    for g, n in group_hits.items():
        expects = {h["expect"] for h in HOOKS if h["group"] == g and h["kind"] == "core"}
        want = expects.pop() if len(expects) == 1 else 1
        if n != want:
            report.append((g, "组内命中 %d 次，预期 %d 次 → 致命（上游改版）" % (n, want), "fatal"))
            fatal = True
    for h in HOOKS:
        text = out.get(h["file"])
        if text is None:
            continue
        try:
            new = h["build"](cfg)
        except Exception as exc:                                   # noqa: BLE001
            report.append((h["name"], "生成替换串失败：%s" % exc, "fatal"))
            fatal = True
            continue
        n = len(h["re"].findall(text))
        if n == 0:
            if h["kind"] == "text" or h["group"]:
                report.append((h["name"], "该文件无此形态，跳过" if h["group"] else "该文件无此文案，跳过", "skip"))
            else:
                report.append((h["name"], "未命中 → 致命（文件可能已换版本）", "fatal"))
                fatal = True
            continue
        if n != h["expect"] and h["kind"] == "core":
            report.append((h["name"], "命中 %d 次，预期 %d 次 → 致命，请人工确认" % (n, h["expect"]),
                           "fatal"))
            fatal = True
            continue
        label = "OK ×%d" % n
        if n != h["expect"] and h["kind"] == "core":
            label = "OK ×%d（预期 %d）" % (n, h["expect"])
        elif h["kind"] == "text" and n != h["expect"]:
            label = "OK ×%d（该文案出现 %d 处，已全部同步）" % (n, n)
        report.append((h["name"], label, "ok"))
        out[h["file"]] = h["re"].sub(lambda _m: new, text)
    if verbose:
        print("\n[挂钩]")
        for name, msg, st in report:
            flag = {"ok": "  ", "skip": " - ", "fatal": "!! "}[st]
            print("%s%-40s %s" % (flag, name, msg))
    return out, fatal


def node_check(samples):
    node = shutil.which("node")
    if not node:
        return True, "未找到 node，跳过语法校验"
    tmp = tempfile.mkdtemp(prefix="rochk")
    try:
        for name, s in samples.items():
            p = os.path.join(tmp, name[:-3] + ".mjs")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(s)
            r = subprocess.run([node, "--check", p], capture_output=True, text=True)
            if r.returncode != 0:
                return False, "%s 语法校验失败：%s" % (name, (r.stderr or "").strip()[:900])
        return True, "node --check 全部通过"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def do_apply(build_dir, cfg, dry=False):
    contents = load_build(build_dir)      # 顺带把真实 build 目录与文件名写入 RESOLVE
    bld = RESOLVE.get("dir") or build_dir
    names = RESOLVE.get("names") or {}
    out, fatal = run_hooks(contents, cfg)
    if fatal:
        raise SystemExit("\n有致命挂钩未通过，未写入任何文件。可先跑 scan 排查，或用 reset 回官方值。")
    changed = {n: out[n] for n in out if out[n] != contents[n]}
    if not changed:
        print("\n当前数值已与目标完全一致，无需改动。")
        return 0
    ok, msg = node_check(changed)
    print("\n[语法] %s" % msg)
    if not ok:
        raise SystemExit("语法校验未通过，未写入任何文件。")
    if dry:
        print("\n[dry-run] 将要改写：%s" % "、".join(sorted(names.get(n, n) for n in changed)))
        return 0
    bk = os.path.join(BACKUP_ROOT, time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(bk, exist_ok=True)
    for n in changed:
        shutil.copy2(os.path.join(bld, names.get(n, n)), os.path.join(bk, names.get(n, n)))
    with open(os.path.join(bk, "本次配置.json"), "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
    print("\n[备份] %s" % bk)
    for n in sorted(changed):
        write_text(os.path.join(bld, names.get(n, n)), out[n])
        print("  已写入 %s" % names.get(n, n))
    print("\n完成。用 serve_local.py 起服务会自动重算缓存哈希，刷新页面即生效。")
    return 0


def _set(d, path, val):
    ks = path.split(".")
    for k in ks[:-1]:
        d = d.setdefault(k, {})
    d[ks[-1]] = val


def read_cfg(build_dir):
    """从 build 文件反解当前实际数值（不打印）。"""
    c = load_build(build_dir)
    cur = json.loads(json.dumps(OFFICIAL))
    for h in HOOKS:
        if h["read"] is None or h["file"] not in c:
            continue
        m = h["re"].search(c[h["file"]])
        if not m:
            continue
        try:
            v = h["read"](m.group(0))
        except Exception:                                          # noqa: BLE001
            continue
        key = {"属性点·创建角色初始点数": "statPoints.initial",
               "技能点·结算显示 DQ": "talentPointsPerJobLevel",
               "经验·局内战斗经验 gainExp": "exp.run",
               "经验·局外角色经验（属性点来源）": "exp.base",
               "经验·职业经验（技能点来源）": "exp.job",
               "金钱·掉落金钱入账": "zeny.drop",
               "金钱·全局 Zeny 基准 zenyMult": "zeny.total",
               "掉落·料理/肉倍率 potionDropMult": "drop.meat"}.get(h["name"])
        if key:
            _set(cur, key, v)
    m = re.search(r"function dU\(t\)\{[^{}]*\}", c[SL])
    if m:
        body = m.group(0)
        g = re.search(r"Math\.floor\(a/(\d+)\)\+ ?(\d+)", body)
        if g:
            _set(cur, "statPoints.perLevelDivisor", int(g.group(1)))
            _set(cur, "statPoints.perLevelBase", int(g.group(2)))
        mm = re.search(r"\)\*([\d.]+);", body)
        _set(cur, "statPoints.multiplier", float(mm.group(1)) if mm else 1)
    # 专精限制状态：以分支锁 UK 为准（它是唯一权威判定点）
    uk = re.search(r"function UK\(t,e\)\{[^{}]*\}", c[SL])
    if uk:
        _set(cur, "talentLimits",
             "unlocked" if re.search(r"UK\(t,e\)\{return!0\}", uk.group(0)) else "official")
    return cur


def do_show(build_dir):
    cur = read_cfg(build_dir)
    s, n = cur["statPoints"], num(cur["talentPointsPerJobLevel"])
    print("\n当前数值（读自 %s）" % build_dir)
    print(json.dumps(cur, ensure_ascii=False, indent=2))
    print("\n换算：")
    print("  属性点 = (floor(lv / %s) + %s) × %s；创建角色另送 %s 点"
          % (s["perLevelDivisor"], s["perLevelBase"], s["multiplier"], s["initial"]))
    print("  技能点 = 每职业等级 %s 点；一转/二转天赋池 %s，三转 %s"
          % (fmt(n), fmt(int(POOL[1] * n)), fmt(int(POOL[3] * n))))
    print("  经验   = 局内 ×%s ／ 局外角色 ×%s ／ 职业 ×%s"
          % (fmt(cur["exp"]["run"]), fmt(cur["exp"]["base"]), fmt(cur["exp"]["job"])))
    print("  金钱   = 掉落 ×%s ／ 全局 Zeny ×%s；料理掉量 ×%s"
          % (fmt(cur["zeny"]["drop"]), fmt(cur["zeny"]["total"]), fmt(cur["drop"]["meat"])))
    print("  专精   = %s"
          % ("已全解锁（转职后三系天赋随便点，无分支/前置/行门槛/互斥限制）"
             if cur.get("talentLimits") == "unlocked" else "官方限制"))
    return cur


def _w(s):
    """终端显示宽度：中日韩字符按 2 计。"""
    return sum(2 if ord(ch) > 0x2E7F else 1 for ch in str(s))


def _pad(s, n):
    s = str(s)
    return s + " " * max(0, n - _w(s))


def do_changes(build_dir):
    """最直观的一屏：官方值 → 你想要的值 → 游戏文件现在的实际值，并判断是否已生效。"""
    cur = read_cfg(build_dir)
    tgt = MY_PRESET
    n = num(cur["talentPointsPerJobLevel"])
    tn = num(tgt["talentPointsPerJobLevel"])

    def stat(c):
        s = c["statPoints"]
        m = num(s["multiplier"])
        return "初始%s；(floor(lv/%s)+%s)%s" % (
            fmt(s["initial"]), fmt(s["perLevelDivisor"]), fmt(s["perLevelBase"]),
            "" if m == 1 else " ×%s" % fmt(m))

    def tal(c):
        k = num(c["talentPointsPerJobLevel"])
        return "每职业等级 %s 点（一转池 %s／三转 %s）" % (
            fmt(k), fmt(int(POOL[1] * k)), fmt(int(POOL[3] * k)))

    def exp(c):
        return "局内×%s 角色×%s 职业×%s" % (
            fmt(c["exp"]["run"]), fmt(c["exp"]["base"]), fmt(c["exp"]["job"]))

    def zeny(c):
        return "掉落×%s 全局×%s" % (fmt(c["zeny"]["drop"]), fmt(c["zeny"]["total"]))

    def meat(c):
        return "×%s" % fmt(c["drop"]["meat"])

    def lim(c):
        return "已全解锁" if str(c.get("talentLimits")).lower() == "unlocked" else "官方限制"

    rows = [
        ("属性点", lambda c: stat(c)),
        ("技能/天赋点", lambda c: tal(c)),
        ("经验倍率", lambda c: exp(c)),
        ("金钱倍率", lambda c: zeny(c)),
        ("料理掉量", lambda c: meat(c)),
        ("专精限制", lambda c: lim(c)),
    ]
    _, names = resolve_build(build_dir)
    print("\n" + "=" * 68)
    print("  RO-Survivors 改动一览   （游戏更新覆盖文件后，跑 restore 即可全部刷回）")
    print("=" * 68)
    print("  %-12s %s" % (_pad("项目", 12), _pad("官方默认", 26) + "→ " + "你想要的值"))
    print("  " + "-" * 64)
    drifted = []
    for label, fn in rows:
        o = fn(OFFICIAL)
        t = fn(tgt)
        c = fn(cur)
        same = (o == c)  # 当前是否还是官方值
        applied = (t == c)
        mark = "✅已生效" if applied else ("⬜未改动" if same else "⚠️不一致")
        if not applied:
            drifted.append(label)
        print("  %-12s %s → %s" % (_pad(label, 12), _pad(o, 26) , t))
        print("  %-12s   现在实际：%s   %s" % ("", c, mark))
    print("  " + "-" * 64)
    if not drifted:
        print("  结论：全部改动 ✅ 已生效，与预设完全一致。")
    else:
        print("  结论：以下项与预设不一致 → %s" % "、".join(drifted))
        print("  一键恢复到预设：python 数值调整.py restore")
    print("=" * 68)
    print("  改单项：python 数值调整.py set --stat-mult 2 --talent 5 --exp 3 --zeny 2")
    print("  看诊断：python 数值调整.py scan    回官方：python 数值调整.py reset")
    print("=" * 68)
    return cur


def do_scan(build_dir):
    c = load_build(build_dir)
    print("\n[挂钩命中]")
    for h in HOOKS:
        t = c.get(h["file"])
        if t is None:
            print("  --  %-40s 文件不存在(%s)" % (h["name"], h["file"]))
            continue
        n = len(h["re"].findall(t))
        if h["group"]:
            mark = "OK " if n > 0 else "~  "
        else:
            mark = "OK " if n == h["expect"] else ("!! " if n == 0 and h["kind"] == "core" else "*  ")
        print("  %s %-40s %d/%d  %s" % (mark, h["name"], n, h["expect"], h["note"]))


# 安卓离线 APK 的固定适配补丁（与 android-app/build.py 保持一致）
# 热更新下载到官方文件后，必须用同样的规则重新打补丁，否则离线能力会退化。
ANDROID_COMPAT_SHIM = """    <script>
(function(){
  if(!Object.hasOwn)Object.hasOwn=function(o,k){return Object.prototype.hasOwnProperty.call(o,k);};
  if(!Array.prototype.at)Array.prototype.at=function(i){i=Math.trunc(i)||0;return i<0?this[Math.max(0,this.length+i)]:this[i];};
  if(!String.prototype.at)String.prototype.at=function(i){i=Math.trunc(i)||0;return i<0?this[Math.max(0,this.length+i)]:this[i];};
  if(!Array.prototype.findLast)Array.prototype.findLast=function(f,t){for(var i=this.length-1;i>=0;i--)if(f.call(t,this[i],i,this))return this[i];};
  if(!Array.prototype.findLastIndex)Array.prototype.findLastIndex=function(f,t){for(var i=this.length-1;i>=0;i--)if(f.call(t,this[i],i,this))return i;return -1;};
  if(typeof AbortSignal!=="undefined"&&!AbortSignal.timeout)AbortSignal.timeout=function(ms){var c=new AbortController();setTimeout(function(){c.abort(new DOMException("TimeoutError","TimeoutError"));},ms);return c.signal;};
  try{delete Navigator.prototype.serviceWorker;}catch(e){}
})();
</script>
"""

ANDROID_OFFLINE_CONFIGS = {
    "cloud-save-config.json": {"supabaseUrl": "https://offline.invalid",
                               "publishableKey": "", "allowedOrigins": []},
    "standalone-town-config.json": {"supabaseUrl": "https://offline.invalid",
                                    "publishableKey": "", "room": "offline"},
    "standalone-party-config.json": {"enabled": False},
}


def _compat_rules():
    """生成安卓离线适配规则（与 build.py 的 prepare_game_assets 等价）。"""
    out = []
    def add(name, file, pattern, replacement, expect=1, kind="core"):
        out.append({"name": name, "file": file, "pattern": pattern,
                    "replacement": replacement, "expect": expect, "kind": kind})

    for line in (
        '    <link rel="preconnect" href="https://fonts.googleapis.com" />\r?\n',
        '    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />\r?\n',
        '    <link rel="stylesheet" href="https://fonts.googleapis.com/css2\\?family=Nunito:wght@600;700;800;900&family=Cinzel:wght@900&family=Cinzel\\+Decorative:wght@900&display=swap" />\r?\n',
    ):
        add("离线·移除外部字体请求", "index.html", line, "", 0, "text")
    add("离线·旧版 WebView 兼容垫片", "index.html",
        "  <head>\n", "  <head>\n" + ANDROID_COMPAT_SHIM, 1, "core")
    add("离线·存档适配器去顶层 await", "save-storage.js",
        r"export const progressStorage = globalThis\.window === globalThis \? await initialize\(\) : undefined;",
        "export const progressStorage = globalThis.window === globalThis ? localStorage : undefined;",
        1, "core")
    add("离线·Pixi 系统防护", "main-B5fPZH1M.js",
        r"_addSystems\(e\)\{let t;for\(t in e\)\{const s=e\[t\];this\._addSystem\(s\.value,s\.name\)\}\}",
        "_addSystems(e){let t;for(t in e){const s=e[t];if(s&&typeof s.value==='function')this._addSystem(s.value,s.name)}}",
        0, "text")
    for fname, cfg in ANDROID_OFFLINE_CONFIGS.items():
        out.append({"name": "离线·" + fname, "file": fname, "pattern": "",
                    "replacement": json.dumps(cfg, ensure_ascii=False, indent=2),
                    "expect": 1, "kind": "whole"})

    # 把原作「必须在线/注册账号」的功能在离线模式下全部放开：
    # 保留 isStandaloneGame() 的本地存档/本地塔路由，只移除账号门槛，
    # 排行榜与邮件改用本地存档数据，绝不发起真实网络请求。
    js = "main-B5fPZH1M.js"
    add("离线·天梯页签在离线模式可见", js,
        r'Nt\("tk-nav"\)\.innerHTML=z\.filter\(entry=>!isStandaloneGame\(\)\|\|entry\.id!=="ladder"\)\.map\(',
        'Nt("tk-nav").innerHTML=z.map(')
    add("离线·无尽塔数据加载解除登录门槛", js,
        r'i&&\(s1\(a\)\.then\(j=>\{o=j,_1\(j\.progress\.best\),C\(\)\},\(\)=>\{r=d\("No se puede consultar la torre ahora mismo\. Prueba dentro de un momento\."\),C\(\)\}\),E\(\)\)',
        '(s1(a).then(j=>{o=j,_1(j.progress.best),C()},()=>{r=d("No se puede consultar la torre ahora mismo. Prueba dentro de un momento."),C()}),E())')
    add("离线·无尽塔详情解除账号提示", js,
        r'i\|\|U\.push\(d\("La Endless Tower necesita una cuenta registrada: el servidor comprueba cada partida para las puntuaciones\. Crea una o entra en la tuya desde la portada\."\)\)',
        'if(!i&&!isStandaloneGame())U.push(d("La Endless Tower necesita una cuenta registrada: el servidor comprueba cada partida para las puntuaciones. Crea una o entra en la tuya desde la portada."))')
    add("离线·无尽塔开始按钮不要求账号", js,
        r'const z=Pu\(j\)&&D>0&&\(i\|\|!1\)',
        'const z=Pu(j)&&D>0&&(i||isStandaloneGame())')
    add("离线·天梯排行榜基于本地存档生成", js,
        r'E=\(\)=>\{if\(isStandaloneGame\(\)\)return;x="",uB\(p\|\|"current",b\)\.then\(j=>\{v=j,p=j\.season,C\(\)\},\(\)=>\{x=d\("No se puede consultar el ladder ahora mismo\. Prueba dentro de un momento\."\),s==="ladder"&&C\(\)\}\)\}',
        'E=()=>{if(isStandaloneGame()){const season=new Date().toISOString().slice(0,7);'
        'const rows=Tn().filter(U=>!U.dev&&U.id!=="dev").map(U=>{const q=Xn(U);'
        'return{name:U.name,job:U.job||U.promotion||"soul_linker",score:q.best||0,wave:q.reached||0}})'
        '.sort((U,Y)=>Y.score-U.score||Y.wave-U.wave).map((U,Y)=>({...U,rank:Y+1}));'
        'v={season,rows,me:rows};p=season;C();return}'
        'x="",uB(p||"current",b).then(j=>{v=j,p=j.season,C()},()=>{x=d("No se puede consultar el ladder ahora mismo. Prueba dentro de un momento."),s==="ladder"&&C()})}')
    add("离线·天梯详情解除账号提示", js,
        r'\$=\(\)=>\{if\(!i\)\{Nt\("tk-detail"\)\.innerHTML=`<div class="info-panel">\$\{d\("El ladder es de las partidas comprobadas por el servidor: necesitas una cuenta registrada\."\)\}</div>`;return\}',
        '$=()=>{if(!i&&!isStandaloneGame()){Nt("tk-detail").innerHTML=`<div class="info-panel">${d("El ladder es de las partidas comprobadas por el servidor: necesitas una cuenta registrada.")}</div>`;return}')
    add("离线·邮件改为本地空箱", js,
        r'async function hT\(\)\{if\(!en\(\)\)return null;try\{return await et\("GET","mail"\)\}catch\{return null\}\}',
        'async function hT(){if(isStandaloneGame())return{mail:[],pending:0};if(!en())return null;try{return await et("GET","mail")}catch{return null}}')
    add("离线·隐藏注册账号入口", js,
        r'e\("pb-register"\)\.classList\.toggle\("hidden",!!c\)',
        'e("pb-register").classList.toggle("hidden",!!c||isStandaloneGame())')
    return out


def do_export_patch(path, cfg=None):
    """把 MY_PRESET（或指定配置）与安卓离线适配展开为常量替换规则。"""
    cfg = json.loads(json.dumps(MY_PRESET if cfg is None else cfg))
    rules = []
    for h in HOOKS:
        try:
            replacement = h["build"](cfg)
        except Exception as exc:                                   # noqa: BLE001
            raise SystemExit("导出补丁规则失败（%s）：%s" % (h["name"], exc))
        rules.append({
            "name": h["name"],
            "file": h["file"],
            "pattern": h["re"].pattern,
            "replacement": replacement,
            "expect": h["expect"],
            "kind": h["kind"],
            "group": h["group"],
        })
    rules.extend(_compat_rules())
    out = {
        "preset": cfg,
        "version": 1,
        "note": "Generated by 数值调整.py export-patch; applied by Android hot updater.",
        "rules": rules,
    }
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    # 统一 LF 换行：保证 Windows 本地与 Linux Actions 算出的 rulesSha256 一致
    p.write_bytes((json.dumps(out, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    print("已导出 %d 条补丁规则（数值 %d + 离线适配 %d）：%s"
          % (len(rules), len(HOOKS), len(rules) - len(HOOKS), p))
    return out


def cli(argv=None):
    ap = argparse.ArgumentParser(prog="数值调整.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", default="changes",
                    choices=["show", "changes", "scan", "set", "apply", "reset", "save", "restore",
                             "export-patch"])
    ap.add_argument("config", nargs="?", help="apply 读入的 JSON / save 写出的路径 / export-patch 输出路径")
    ap.add_argument("--build", default=DEFAULT_BUILD, help="build 目录")
    ap.add_argument("--preset", help="export-patch 使用的数值配置 JSON（覆盖 MY_PRESET）")
    ap.add_argument("--dry-run", action="store_true", help="只预览，不写文件")
    ap.add_argument("--stat-initial", type=int, help="创建角色初始属性点（官方 48）")
    ap.add_argument("--stat-base", type=int, help="属性点公式基数 B（官方 3）")
    ap.add_argument("--stat-divisor", type=int, help="属性点公式除数 D（官方 5）")
    ap.add_argument("--stat-mult", type=float, help="属性点整体倍率 M（官方 1）")
    ap.add_argument("--talent", type=float, help="每职业等级技能/天赋点数 N（官方 1）")
    ap.add_argument("--exp", type=float, help="经验总倍率（同时设局内/角色/职业）")
    ap.add_argument("--exp-run", type=float, help="局内战斗经验倍率")
    ap.add_argument("--exp-base", type=float, help="局外角色经验倍率（属性点速度）")
    ap.add_argument("--exp-job", type=float, help="职业经验倍率（技能点速度）")
    ap.add_argument("--zeny", type=float, help="金钱总倍率（掉落+全局）")
    ap.add_argument("--zeny-drop", type=float, help="仅掉落金钱倍率")
    ap.add_argument("--zeny-total", type=float, help="仅全局 Zeny 倍率")
    ap.add_argument("--meat", type=float, help="料理/肉掉落倍率")
    ap.add_argument("--talent-limits", choices=["official", "unlocked"],
                    help="专精/天赋限制：official=官方限制，unlocked=转职后三系全放开")
    ap.add_argument("--unlock-all", action="store_true",
                    help="等价于 --talent-limits unlocked")
    ap.add_argument("--official-limits", action="store_true",
                    help="等价于 --talent-limits official（恢复专精限制）")
    a = ap.parse_args(argv)

    if a.cmd == "export-patch":
        cfg = None
        if a.preset:
            raw = re.sub(r"^\s*//.*$", "", read_text(a.preset), flags=re.M)
            cfg = json.loads(json.dumps(MY_PRESET))
            merge(cfg, json.loads(raw))
        do_export_patch(a.config or os.path.join(HERE, "android-app", "assets", "patch-rules.json"), cfg)
        return 0
    if a.cmd == "scan":
        do_scan(a.build)
        return 0
    if a.cmd == "show":
        do_show(a.build)
        return 0
    if a.cmd == "changes":
        do_changes(a.build)
        return 0
    if a.cmd == "save":
        p = a.config or TEMPLATE_PATH
        cur = read_cfg(a.build)        # 导出文件里当前真实生效的数值，改哪个就改哪个
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("// 这是当前生效数值。把想改的数字改掉，然后执行：python 数值调整.py apply\n"
                     "// statPoints=属性点  talentPointsPerJobLevel=每职业等级技能点\n"
                     "// exp.run=局内战斗 exp.base=局外角色(决定属性点速度) exp.job=职业(决定技能点速度)\n"
                     "// zeny.drop=掉落金钱 zeny.total=全局Zeny   drop.meat=料理掉量\n")
            json.dump(cur, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        print("已导出当前数值：%s" % p)
        return 0

    cfg = json.loads(json.dumps(OFFICIAL))
    if a.cmd == "restore":
        cfg = json.loads(json.dumps(MY_PRESET))
        print("一键恢复到内置预设（游戏更新把文件还原后专用）：")
    elif a.cmd == "apply":
        p = a.config or TEMPLATE_PATH
        if not os.path.exists(p):
            raise SystemExit("找不到配置文件：%s\n先执行  python 数值调整.py save  生成它，改完再 apply。"
                             % p)
        raw = re.sub(r"^\s*//.*$", "", read_text(p), flags=re.M)
        try:
            want = json.loads(raw)
        except ValueError as exc:
            raise SystemExit("配置文件 %s 不是合法 JSON：%s\n（JSON 不支持 // 注释出现在值里，"
                             "注释行请以 // 开头单独成行）" % (p, exc))
        cfg = read_cfg(a.build)        # 以文件当前值为基准，配置文件里写了的项才覆盖
        merge(cfg, want)
        print("配置文件：%s" % p)
    if a.cmd == "set":
        cfg = read_cfg(a.build)          # 以文件当前值为基准，只覆盖你显式指定的项
        for k, v in (("initial", a.stat_initial), ("perLevelBase", a.stat_base),
                     ("perLevelDivisor", a.stat_divisor), ("multiplier", a.stat_mult)):
            if v is not None:
                cfg["statPoints"][k] = v
        if a.talent is not None:
            cfg["talentPointsPerJobLevel"] = a.talent
        if a.exp is not None:
            cfg["exp"] = {"run": a.exp, "base": a.exp, "job": a.exp}
        for k, v in (("run", a.exp_run), ("base", a.exp_base), ("job", a.exp_job)):
            if v is not None:
                cfg["exp"][k] = v
        if a.zeny is not None:
            cfg["zeny"] = {"drop": a.zeny, "total": a.zeny}
        if a.zeny_drop is not None:
            cfg["zeny"]["drop"] = a.zeny_drop
        if a.zeny_total is not None:
            cfg["zeny"]["total"] = a.zeny_total
        if a.meat is not None:
            cfg["drop"]["meat"] = a.meat
        if a.talent_limits is not None:
            cfg["talentLimits"] = a.talent_limits
        if a.unlock_all:
            cfg["talentLimits"] = "unlocked"
        if a.official_limits:
            cfg["talentLimits"] = "official"

    for pth in ("statPoints.initial", "statPoints.perLevelBase", "statPoints.perLevelDivisor"):
        d = cfg
        for k in pth.split(".")[:-1]:
            d = d[k]
        if d[pth.split(".")[-1]] < 1:
            raise SystemExit("%s 必须 ≥ 1" % pth)
    if num(cfg["statPoints"]["multiplier"]) < 1:
        raise SystemExit("属性点倍率 M 必须 ≥ 1")
    if num(cfg["talentPointsPerJobLevel"]) < 1:
        raise SystemExit("技能点每级点数 N 必须 ≥ 1")
    # 天赋点是「点」，只能整数；否则界面会出现半点是
    if not float(cfg["talentPointsPerJobLevel"]).is_integer():
        raise SystemExit("技能点每级点数 N 必须是整数（当前 %s）。想加量请改 --exp-job。"
                         % fmt(cfg["talentPointsPerJobLevel"]))
    if not float(cfg["statPoints"]["multiplier"]).is_integer():
        print("提示：属性点倍率 M 取非整数（%s）会让可用属性点出现小数，建议用整数。"
              % fmt(cfg["statPoints"]["multiplier"]))
    for grp in ("exp", "zeny", "drop"):
        for k, v in cfg[grp].items():
            if num(v) <= 0:
                raise SystemExit("%s.%s 必须 > 0" % (grp, k))

    print("\n目标配置")
    print(json.dumps(cfg, ensure_ascii=False, indent=2))
    rc = do_apply(a.build, cfg, dry=a.dry_run)
    if a.cmd in ("restore", "reset") and not a.dry_run and rc == 0:
        do_changes(a.build)
    return rc


if __name__ == "__main__":
    sys.exit(cli())
