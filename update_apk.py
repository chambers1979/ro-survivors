#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RO-Survivors 一键更新 APK（自有仓库模式）
======================================
数据源统一为 GitHub 上用户自己的 fork（默认 chambers1979/ro-survivors）：

  1) 从上游仓库同步最新文件树；按「数值调整.py」的 MY_PRESET 导出补丁规则，
     只对受影响的少量文件应用补丁，通过 GitHub Git Data API 直接提交到
     自有仓库（仓库内即保存「上游 + 完整数值方案」的可运行代码）。
  2) 从自有仓库按 git blob SHA-1 指纹增量下载到本地工程。
  3) 校验本地数值关键标记确实生效。
  4) 重新生成并签名独立的安卓离线 APK（android-app/RO-Survivors-Android.apk）。
  5) 重新生成 Windows 桌面程序（desktop-app/RO-Survivors-Windows/RO-Survivors.exe），
     内置 Chromium 与全部游戏资源，双击即玩，无浏览器、无服务端。

手机端热更新同样只指向自有仓库，拉到的即已含数值方案的文件，不再需要
在手机上应用补丁规则，也不会再因上游改写核心函数而挂钩失配。

以后直接跑（双击 update_apk.bat 或命令行 python update_apk.py）即可，默认无需任何参数。

数值来源：默认取「数值调整.py」顶部的 MY_PRESET（初始 96 / 属性点×3 / 经验·金钱·料理×10 /
专精全解锁）；根目录的 数值配置.json 是旧存档，不会被默认读取。要临时改数值可传 --config。

用法：
  python update_apk.py                         完整流程（推荐，直接跑）
  python update_apk.py --config 数值配置.json    用自定义配置覆盖 MY_PRESET 生成仓库内补丁
  python update_apk.py --no-sync               跳过步骤 1，直接从自有仓库下载
  python update_apk.py --skip-build            只同步仓库 + 下载，不打包
  python update_apk.py --no-desktop            只构建 APK，跳过 Windows 桌面程序
  python update_apk.py --prune                 额外删除本地前端中仓库已移除的文件
  python update_apk.py --dry-run               只计算补丁差异，不推送仓库
  python update_apk.py --force                 允许覆盖自有仓库上的非脚本提交

任何一步失败都会立即中止，不会产出未应用数值或半更新的产物。
"""

import argparse
import base64
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent
APP_DIR = ROOT / "android-app"
CACHE = ROOT / ".sync-cache"
UPSTREAM_REPO = "https://github.com/Unknown-ai-game/ro-survivors-github-page"
FORK_REPO = "https://github.com/chambers1979/ro-survivors"
BRANCH = "main"
FRONTEND = "ro-survivors-frontend-2026-12-02/"
PATCH_META = ".ro-patch-meta.json"
# 自有仓库需要跨同步保留的工具文件与目录（不被上游文件树覆盖）
OWN_TOOL_FILES = {"auto_patch_fork.py", "update_apk.py", "数值调整.py", "数值配置.json"}
OWN_PREFIXES = (".github/",)
TUNER = ROOT / "数值调整.py"
BUILDER = APP_DIR / "build.py"
APK_OUT = APP_DIR / "RO-Survivors-Android.apk"
DESKTOP_BUILDER = ROOT / "desktop-app" / "build.py"
DESKTOP_OUT = ROOT / "desktop-app" / "RO-Survivors-Windows" / "RO-Survivors.exe"
WORKERS = 8

# 本机独有文件/目录，即使仓库将来出现同名路径也绝不覆盖或删除
PROTECTED_TOP = {"android-app", "desktop-app", ".sync-cache", ".workbuddy", "数值备份"}
PROTECTED_FILES = {"数值调整.py", "数值配置.json", "update_apk.py", "update_apk.bat"}


def step(title):
    print("\n" + "=" * 72, flush=True)
    print("  %s" % title, flush=True)
    print("=" * 72, flush=True)


def run(cmd, cwd=None):
    print("+ " + " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], cwd=str(cwd or ROOT), check=True)


def parse_repo(url):
    parts = urllib.parse.urlparse(url.rstrip("/"))
    seg = [s for s in parts.path.split("/") if s]
    if len(seg) < 2:
        raise ValueError("无效的 GitHub 仓库地址：%s" % url)
    return seg[-2], seg[-1].removesuffix(".git")


def is_own_tool(rel):
    """自有仓库的自动化脚本与工作流，同步时必须保留。"""
    return rel in OWN_TOOL_FILES or rel.startswith(OWN_PREFIXES)


def github_token():
    tok = os.environ.get("GITHUB_TOKEN", "").strip()
    if tok:
        return tok
    # gh CLI 的 token 会自动刷新，且不依赖 git credential manager 联网
    try:
        p = subprocess.run(["gh", "auth", "token"], text=True, capture_output=True,
                           timeout=10, check=False)
        if p.returncode == 0 and p.stdout.strip():
            return p.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    env = dict(os.environ, GCM_INTERACTIVE="never", GIT_TERMINAL_PROMPT="0")
    try:
        cred = subprocess.run(
            ["git", "credential", "fill"],
            input="protocol=https\nhost=github.com\n\n",
            text=True, capture_output=True, timeout=10, env=env, check=False,
        ).stdout
        for line in cred.splitlines():
            if line.startswith("password="):
                tok = line.split("=", 1)[1].strip()
                if tok:
                    return tok
    except subprocess.TimeoutExpired:
        pass
    raise RuntimeError("找不到 GitHub 凭证：请设置 GITHUB_TOKEN、登录 gh 或配置 git credential")


API_MIRROR_ONLY = False


def api_request(method, path, data=None, token=None, timeout=90):
    global API_MIRROR_ONLY
    headers = {
        "User-Agent": "ro-survivors-updater",
        "Accept": "application/vnd.github+json",
        "Accept-Encoding": "gzip",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    body = json.dumps(data).encode("utf-8") if data is not None else None
    if body is not None:
        headers["Content-Type"] = "application/json"
    urls = []
    if not API_MIRROR_ONLY:
        urls.append("https://api.github.com" + path)
    urls.append("https://gh-proxy.com/https://api.github.com" + path)
    for idx, url in enumerate(urls):
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    raw = r.read()
                    if r.headers.get("Content-Encoding", "").lower() == "gzip":
                        raw = gzip.decompress(raw)
                    return json.loads(raw.decode("utf-8")) if raw else {}
            except urllib.error.HTTPError as exc:
                if exc.code in (500, 502, 503, 504) and attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                if idx == 0 and exc.code in (500, 502, 503, 504):
                    break
                raise
            except (urllib.error.URLError, OSError, TimeoutError):
                if idx == 0:
                    API_MIRROR_ONLY = True
                    print("api.github.com 直连不畅，后续统一走 gh-proxy.com 镜像", flush=True)
                    break
                raise
    raise RuntimeError("GitHub API 直连与镜像均失败")


RAW_MIRROR_ONLY = False


def http_get(url, timeout=90, retries=2):
    global RAW_MIRROR_ONLY
    is_raw = "raw.githubusercontent.com/" in url
    if is_raw and RAW_MIRROR_ONLY:
        urls = ["https://gh-proxy.com/" + url]
    else:
        urls = [url] + (["https://gh-proxy.com/" + url] if is_raw else [])
    last = None
    for idx, target in enumerate(urls):
        # 直连 raw 偶发卡死（尤其大文件），短超时后立刻切镜像，避免整轮同步挂住。
        direct_raw = idx == 0 and is_raw and not RAW_MIRROR_ONLY
        t = min(timeout, 25) if direct_raw else timeout
        tries = 1 if direct_raw else retries
        for i in range(tries):
            try:
                req = urllib.request.Request(target, headers={
                    "User-Agent": "ro-survivors-updater",
                    "Accept-Encoding": "gzip",
                    "Accept": "application/vnd.github+json",
                })
                with urllib.request.urlopen(req, timeout=t) as r:
                    data = r.read()
                    if r.headers.get("Content-Encoding", "").lower() == "gzip":
                        data = gzip.decompress(data)
                    return data
            except Exception as exc:  # noqa: BLE001
                last = exc
                if direct_raw:
                    RAW_MIRROR_ONLY = True
                    print("  raw 直连不畅，后续统一走 gh-proxy.com 镜像", flush=True)
                if i + 1 < tries:
                    time.sleep(1.5 * (i + 1))
    raise RuntimeError("下载失败（含镜像回退）：%s\n%s" % (url, last))


def blob_sha(data):
    return hashlib.sha1(b"blob %d\x00" % len(data) + data).hexdigest()


def file_blob_sha(path):
    h = hashlib.sha1()
    h.update(b"blob %d\x00" % path.stat().st_size)
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def is_protected(rel):
    return rel.split("/")[0] in PROTECTED_TOP or rel in PROTECTED_FILES


# ---------------------------------------------------------------------------
# 步骤 1：同步上游 + 在自有仓库内应用数值补丁并提交
# ---------------------------------------------------------------------------

def read_remote_meta(f_api, fork_tree, token):
    """读取自有仓库 main 上的 .ro-patch-meta.json，用于与云端 Actions 共享幂等状态。"""
    entry = next((e for e in fork_tree["tree"]
                  if e["path"] == PATCH_META and e.get("type") == "blob"), None)
    if not entry:
        return {}
    try:
        blob = api_request("GET", f_api + "/git/blobs/" + entry["sha"], token=token)
        return json.loads(base64.b64decode(blob["content"]).decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        print("读取自有仓库补丁元数据失败（按首次同步处理）：%s" % exc, flush=True)
        return {}


def export_rules(config=None):
    CACHE.mkdir(parents=True, exist_ok=True)
    out = CACHE / "active-patch-rules.json"
    cmd = [sys.executable, str(TUNER)]
    if config:
        cfg = Path(config)
        if not cfg.is_absolute():
            cfg = ROOT / cfg
        cmd += ["--preset", str(cfg)]
    cmd += ["export-patch", str(out)]
    run(cmd)
    data = json.loads(out.read_text(encoding="utf-8"))
    rules = data["rules"]
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    return rules, digest


def logical_prefix(file):
    base = file.rsplit("/", 1)[-1]
    for p in ("soul_linker-", "main-", "talents-"):
        if base.startswith(p) and base.endswith(".js"):
            return p
    return base


def matches_rule(rule, rel_path):
    prefix = logical_prefix(rule["file"])
    base = rel_path.rsplit("/", 1)[-1]
    if prefix.endswith("-"):
        return base.startswith(prefix) and base.endswith(".js")
    return base == prefix


def apply_rules(rel, text, rules):
    """与 Android HotUpdate.applyRules 等价的 Python 实现。"""
    group_hits = {}
    for r in rules:
        if not matches_rule(r, rel):
            continue
        if r.get("kind", "core") == "whole":
            text = r["replacement"]
            continue
        pattern = r.get("pattern", "")
        if not pattern:
            continue
        expected = r.get("expect", 1)
        found = list(re.finditer(pattern, text))
        count = len(found)
        out = []
        pos = 0
        for m in found:
            out.append(text[pos:m.start()])
            out.append(r["replacement"])
            pos = m.end()
        out.append(text[pos:])
        if count > 0:
            key = r.get("group") or ("\0" + r["name"])
            group_hits[key] = group_hits.get(key, 0) + count
            text = "".join(out)
        if r.get("kind", "core") == "core" and not r.get("group") and count != expected:
            raise RuntimeError(
                "补丁规则失配：%s（%s 命中 %d/%d），已中止以保护数值" % (r["name"], rel, count, expected)
            )
    for r in rules:
        if not matches_rule(r, rel) or r.get("kind", "core") != "core" or not r.get("group"):
            continue
        n = group_hits.get(r["group"], 0)
        if n != r.get("expect", 1):
            raise RuntimeError(
                "补丁规则组失配：%s（%s 命中 %d/%d），已中止以保护数值"
                % (r["group"], rel, n, r.get("expect", 1))
            )
    if rel.endswith(".css"):
        text = text.replace("dvh", "vh").replace("svh", "vh").replace("lvh", "vh")
    return text


def resolve_patch_path(name, tree_entries):
    """规则里的 file 是逻辑文件名，映射到上游仓库中的真实路径。"""
    for cand in (FRONTEND + name, FRONTEND + "build/" + name):
        if cand in tree_entries:
            return cand
    hits = [p for p in tree_entries
            if p.startswith(FRONTEND) and p.rsplit("/", 1)[-1] == name
            and p[len(FRONTEND):].count("/") <= 1]
    if len(hits) == 1:
        return hits[0]
    raise RuntimeError("无法唯一定位补丁目标文件：%s（候选 %s）" % (name, hits[:5]))


def sync_upstream_to_fork(upstream_repo, fork_repo, branch, config=None, dry_run=False, force=False):
    step("1/5 同步上游 → 自有仓库内应用补丁并提交")
    token = github_token()
    u_owner, u_repo = parse_repo(upstream_repo)
    f_owner, f_repo = parse_repo(fork_repo)
    u_api = "/repos/%s/%s" % (u_owner, u_repo)
    f_api = "/repos/%s/%s" % (f_owner, f_repo)

    upstream_sha = api_request("GET", u_api + "/commits/" + branch, token=token)["sha"]
    fork_head = api_request("GET", f_api + "/commits/" + branch, token=token)["sha"]
    if fork_head != upstream_sha:
        print("提示：自有仓库含数值补丁，请勿在 GitHub 网页点 Sync fork（三方合并会报冲突）；"
              "本脚本会以上游最新代码为底重打补丁并生成合并提交。", flush=True)
    upstream_tree = api_request(
        "GET", u_api + "/git/trees/" + upstream_sha + "?recursive=1", token=token, timeout=120
    )
    fork_tree = api_request(
        "GET", f_api + "/git/trees/" + fork_head + "?recursive=1", token=token, timeout=120
    )
    if upstream_tree.get("truncated") or fork_tree.get("truncated"):
        raise RuntimeError("GitHub 文件树不完整")
    # 排除上游自有工具文件与 .github/：工作流和自动化脚本由自己托管，
    # 也避免 GITHUB_TOKEN 修改 workflow 文件的权限限制
    tree_entries = {
        e["path"]: e for e in upstream_tree["tree"]
        if e.get("type") == "blob" and not is_own_tool(e["path"])
    }
    fork_entries = {
        e["path"]: e for e in fork_tree["tree"]
        if e.get("type") == "blob" and not is_own_tool(e["path"])
        and e["path"] != PATCH_META
    }

    rules, rules_digest = export_rules(config)

    # 幂等检查以远端 .ro-patch-meta.json 为准，兼容云端 Actions 与本地脚本交替运行
    remote_meta = read_remote_meta(f_api, fork_tree, token)
    fork_digest = hashlib.sha256(json.dumps(
        sorted((p, e["sha"]) for p, e in fork_entries.items()),
        ensure_ascii=False,
    ).encode("utf-8")).hexdigest()
    last_push_file = CACHE / "last-fork-push.json"
    last_push = json.loads(last_push_file.read_text(encoding="utf-8")) if last_push_file.is_file() else {}
    if (remote_meta.get("upstreamCommit") == upstream_sha
            and remote_meta.get("rulesSha256") == rules_digest
            and remote_meta.get("contentDigest") == fork_digest):
        print("自有仓库已是最新（含当前上游与数值补丁）：%s" % fork_head[:12], flush=True)
        return fork_head, upstream_sha

    # 安全护栏：仅拦截真正的手工提交，云端自动提交（auto_patch_fork.py）视为合法
    if not force and remote_meta.get("patchedBy") not in ("auto_patch_fork.py", "update_apk.py") \
            and last_push.get("forkCommit") and fork_head != last_push.get("forkCommit"):
        raise RuntimeError(
            "自有仓库 main 存在非本脚本提交（%s）。请确认是否放弃这些改动后加 --force 重试。"
            % fork_head[:12]
        )

    target_files = sorted({r["file"] for r in rules})
    raw_u = "https://raw.githubusercontent.com/%s/%s/%s" % (u_owner, u_repo, upstream_sha)
    patched = {}
    for name in target_files:
        rel = resolve_patch_path(name, tree_entries)
        e = tree_entries.get(rel)
        if e is None:
            raise RuntimeError("上游缺少补丁目标文件：%s" % rel)
        data = http_get("%s/%s" % (raw_u, urllib.parse.quote(rel, safe="/")), timeout=90, retries=3)
        actual = blob_sha(data)
        if actual != e["sha"]:
            raise RuntimeError("上游文件校验失败：%s" % rel)
        text = data.decode("utf-8")
        out_text = apply_rules(rel, text, rules)
        patched[rel] = out_text.encode("utf-8")
        print("  已生成补丁文件：%s（%d → %d 字节）" % (rel, len(data), len(patched[rel])), flush=True)

    # 确认关键数值标记确实生效
    main_js = patched.get(resolve_patch_path("main-B5fPZH1M.js", tree_entries), b"").decode("utf-8", "replace")
    soul_js = patched.get(resolve_patch_path("soul_linker-JI7_ZzFw.js", tree_entries), b"").decode("utf-8", "replace")
    for text, marker in ((soul_js, "iU=96"), (soul_js, "zenyMult:10"),
                         (main_js, "const s=t*10*this.baseMult*"),
                         (main_js, "if (false && current.length")):
        if marker not in text:
            raise RuntimeError("数值校验失败：补丁后代码缺少标记 %s" % marker)

    print("补丁文件 %d 个，规则 %d 条；上游提交 %s" % (len(patched), len(rules), upstream_sha[:12]), flush=True)
    if dry_run:
        print("[dry-run] 未推送仓库", flush=True)
        return fork_head, upstream_sha

    # 以自有仓库当前 tree 为 base，只提交差异条目（含删除上游已移除的文件），
    # 实现覆盖式同步且避免 13000+ 条目的大请求体触发 GitHub 502
    target = {rel: (e["mode"], e["sha"]) for rel, e in tree_entries.items()}
    for rel, content in sorted(patched.items()):
        blob = api_request("POST", f_api + "/git/blobs", {
            "content": base64.b64encode(content).decode("ascii"), "encoding": "base64"
        }, token=token)
        target[rel] = ("100644", blob["sha"])

    ops = {}
    for rel, (mode, sha) in target.items():
        cur = fork_entries.get(rel)
        if cur is None or cur["mode"] != mode or cur["sha"] != sha:
            ops[rel] = {"path": rel, "mode": mode, "type": "blob", "sha": sha}
    for rel in fork_entries:
        if rel not in target:
            ops[rel] = {"path": rel, "mode": "100644", "type": "blob", "sha": None}

    content_digest = hashlib.sha256(json.dumps(
        sorted((p, sha) for p, (_, sha) in target.items()),
        ensure_ascii=False,
    ).encode("utf-8")).hexdigest()
    meta = {
        "upstreamCommit": upstream_sha,
        "rulesSha256": rules_digest,
        "rulesVersion": 2,
        "ruleCount": len(rules),
        "contentDigest": content_digest,
        "patchedBy": "update_apk.py",
        "patchedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    meta_bytes = (json.dumps(meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    meta_blob = api_request("POST", f_api + "/git/blobs", {
        "content": base64.b64encode(meta_bytes).decode("ascii"), "encoding": "base64"
    }, token=token)
    ops[PATCH_META] = {"path": PATCH_META, "mode": "100644", "type": "blob", "sha": meta_blob["sha"]}

    print("差异条目 %d 个（补丁 %d 个）" % (len(ops), len(patched)), flush=True)
    head_commit = api_request("GET", f_api + "/git/commits/" + fork_head, token=token)
    new_tree = api_request("POST", f_api + "/git/trees", {
        "base_tree": head_commit["tree"]["sha"], "tree": list(ops.values())
    }, token=token)
    parents = [fork_head] if fork_head == upstream_sha else [fork_head, upstream_sha]
    commit = api_request("POST", f_api + "/git/commits", {
        "message": "Sync upstream %s + apply custom stats patch (%d rules)" % (upstream_sha[:12], len(rules)),
        "tree": new_tree["sha"],
        "parents": parents,
    }, token=token)
    fork_sha = commit["sha"]
    api_request("PATCH", f_api + "/git/refs/heads/" + branch, {"sha": fork_sha, "force": True}, token=token)
    CACHE.mkdir(parents=True, exist_ok=True)
    last_push_file.write_text(json.dumps({
        "forkCommit": fork_sha, "upstreamCommit": upstream_sha,
        "rulesSha256": rules_digest, "pushedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print("已提交到自有仓库：%s（%s）" % (fork_sha[:12], f_api), flush=True)
    return fork_sha, upstream_sha


# ---------------------------------------------------------------------------
# 步骤 2：从自有仓库增量下载到本地
# ---------------------------------------------------------------------------

def sync_from_github(repo_url, branch, prune=False):
    step("2/5 从自有仓库增量下载到本地（指纹校验）")
    owner, repo = parse_repo(repo_url)
    api = "https://api.github.com/repos/%s/%s" % (owner, repo)
    raw = "https://raw.githubusercontent.com/%s/%s" % (owner, repo)
    t0 = time.time()

    commit = json.loads(http_get("%s/commits/%s" % (api, branch), timeout=45))["sha"]
    tree = json.loads(http_get("%s/git/trees/%s?recursive=1" % (api, commit), timeout=120))
    if tree.get("truncated"):
        raise RuntimeError("GitHub 文件树被截断，无法保证同步完整")
    entries = [e for e in tree["tree"] if e.get("type") == "blob"]
    print("仓库：%s/%s (%s)，提交：%s，共 %d 个文件"
          % (owner, repo, branch, commit[:12], len(entries)), flush=True)

    need = []
    same = 0
    for e in entries:
        rel = e["path"]
        if is_protected(rel):
            continue
        dst = ROOT / rel
        try:
            if dst.is_file() and file_blob_sha(dst) == e["sha"]:
                same += 1
                continue
        except OSError:
            pass
        need.append(e)
    print("比对完成：%d 个文件已是最新，需下载 %d 个（%.1f MiB）"
          % (same, len(need), sum(e.get("size", 0) for e in need) / 1048576), flush=True)

    done = 0
    total_bytes = 0
    errors = []

    def fetch_one(e):
        rel = e["path"]
        url = "%s/%s/%s" % (raw, commit, urllib.parse.quote(rel, safe="/"))
        data = http_get(url, timeout=180, retries=3)
        actual = blob_sha(data)
        if actual != e["sha"]:
            raise RuntimeError("校验失败：%s（期望 %s，实际 %s）" % (rel, e["sha"][:10], actual[:10]))
        dst = ROOT / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(dst.name + ".ro-sync-tmp")
        try:
            tmp.write_bytes(data)
            os.replace(tmp, dst)
        finally:
            if tmp.exists():
                tmp.unlink()
        return rel, len(data)

    if need:
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            futs = {pool.submit(fetch_one, e): e["path"] for e in need}
            for fut in as_completed(futs):
                rel = futs[fut]
                try:
                    _, n = fut.result()
                    done += 1
                    total_bytes += n
                    if done % 25 == 0 or done == len(need):
                        print("  已同步 %d/%d（%.1f MiB）" % (done, len(need), total_bytes / 1048576),
                              flush=True)
                except Exception as exc:  # noqa: BLE001
                    errors.append("%s: %s" % (rel, exc))

    if errors:
        print("同步失败的文件（前 10 个）：", file=sys.stderr, flush=True)
        for line in errors[:10]:
            print("  " + line, file=sys.stderr, flush=True)
        raise RuntimeError("有 %d 个文件未能同步，已中止（重跑本脚本可续传）" % len(errors))

    if prune:
        upstream = {e["path"] for e in entries}
        frontend = ROOT / FRONTEND
        if frontend.is_dir():
            removed = 0
            for p in sorted(frontend.rglob("*")):
                if not p.is_file():
                    continue
                rel = p.relative_to(ROOT).as_posix()
                if is_protected(rel) or rel in upstream:
                    continue
                p.unlink()
                removed += 1
            print("已清理仓库不存在的文件：%d 个" % removed, flush=True)

    CACHE.mkdir(parents=True, exist_ok=True)
    (CACHE / "last-sync.json").write_text(json.dumps({
        "repo": "%s/%s" % (owner, repo), "branch": branch, "commit": commit,
        "synced_at": time.strftime("%Y-%m-%d %H:%M:%S"), "downloaded": done,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    print("同步完成：新下载 %d 个文件，耗时 %.1f 秒" % (done, time.time() - t0), flush=True)
    return commit


# ---------------------------------------------------------------------------
# 步骤 3/4：校验 + 构建
# ---------------------------------------------------------------------------

def verify_local_patch():
    step("3/5 校验本地数值方案已固化")
    frontend = ROOT / FRONTEND
    main_js = next(frontend.glob("build/main-*.js"), None)
    soul_js = next(frontend.glob("build/soul_linker-*.js"), None)
    if main_js is None or soul_js is None:
        raise RuntimeError("找不到主脚本 build/main-*.js 或 build/soul_linker-*.js")
    main_text = main_js.read_text(encoding="utf-8")
    soul_text = soul_js.read_text(encoding="utf-8")
    for text, marker in ((soul_text, "iU=96"), (soul_text, "zenyMult:10"),
                         (main_text, "const s=t*10*this.baseMult*"),
                         (main_text, "if (false && current.length")):
        if marker not in text:
            raise RuntimeError("本地数值校验失败：缺少 %s；请确认同步源为自有仓库" % marker)
    print("数值标记全部命中：iU=96 / zenyMult:10 / 经验×10 / 存档码校验解除", flush=True)


def prepare_build_meta(commit, upstream_sha):
    assets = APP_DIR / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    info = {
        "commit": commit,
        "upstreamCommit": upstream_sha,
        "builtAt": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    (assets / "build-info.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    old_rules = assets / "patch-rules.json"
    if old_rules.is_file():
        old_rules.unlink()
    old_pub = assets / "rules-public-key.pem"
    if old_pub.is_file():
        old_pub.unlink()


def build_apk():
    step("4/5 重新生成并签名 APK")
    if not BUILDER.is_file():
        raise FileNotFoundError("找不到 %s" % BUILDER)
    run([sys.executable, str(BUILDER)])
    if not APK_OUT.is_file():
        raise FileNotFoundError("构建结束但未找到 APK：%s" % APK_OUT)
    print("\n更新版 APK：%s（%.1f MiB）" % (APK_OUT, APK_OUT.stat().st_size / 1048576), flush=True)
    return APK_OUT


def build_desktop():
    step("5/5 生成 Windows 桌面程序")
    if not DESKTOP_BUILDER.is_file():
        raise FileNotFoundError("找不到 %s" % DESKTOP_BUILDER)
    run([sys.executable, str(DESKTOP_BUILDER)])
    if not DESKTOP_OUT.is_file():
        raise FileNotFoundError("构建结束但未找到桌面程序：%s" % DESKTOP_OUT)
    size = sum(p.stat().st_size for p in DESKTOP_OUT.parent.rglob("*") if p.is_file()) / 1048576
    print("\n桌面程序：%s（%.1f MiB）" % (DESKTOP_OUT, size), flush=True)
    return DESKTOP_OUT


def main():
    ap = argparse.ArgumentParser(description="同步上游 → 自有仓库内打补丁 → 下到本地 → 生成 APK")
    ap.add_argument("--upstream", default=UPSTREAM_REPO, help="上游仓库地址")
    ap.add_argument("--repo", default=FORK_REPO, help="自有仓库地址（本地下载与热更新源）")
    ap.add_argument("--branch", default=BRANCH, help="分支（默认 main）")
    ap.add_argument("--config", help="用指定的数值配置 JSON 代替内置预设")
    ap.add_argument("--no-sync", action="store_true", help="跳过仓库同步，只从自有仓库下载")
    ap.add_argument("--skip-build", action="store_true", help="不构建 APK 与桌面程序")
    ap.add_argument("--no-desktop", action="store_true", help="只构建 APK，跳过 Windows 桌面程序")
    ap.add_argument("--prune", action="store_true", help="删除本地前端中仓库已移除的文件")
    ap.add_argument("--dry-run", action="store_true", help="只计算补丁差异，不推送")
    ap.add_argument("--force", action="store_true", help="允许覆盖自有仓库上的非脚本提交")
    args = ap.parse_args()

    t0 = time.time()
    fork_sha = ""
    upstream_sha = ""
    print("RO-Survivors 一键工作流（自有仓库即产物）", flush=True)
    print("  上游  %s (%s)" % (args.upstream, args.branch), flush=True)
    print("   ↓ 同步 + 仓库内应用数值补丁并提交（数值源：%s）"
          % (args.config or "数值调整.py MY_PRESET"), flush=True)
    print("  自有仓库  %s (%s)" % (args.repo, args.branch), flush=True)
    print("   ↓ 指纹增量下载（已含补丁）→ 校验 → 构建签名 APK + Windows 桌面程序", flush=True)
    print("  输出  %s" % APK_OUT, flush=True)
    print("        %s" % DESKTOP_OUT, flush=True)
    try:
        if not args.no_sync:
            fork_sha, upstream_sha = sync_upstream_to_fork(
                args.upstream, args.repo, args.branch, args.config, args.dry_run, args.force
            )
        if not args.dry_run:
            fork_sha = sync_from_github(args.repo, args.branch, args.prune)
            verify_local_patch()
            prepare_build_meta(fork_sha, upstream_sha)
            if not args.skip_build:
                build_apk()
                if not args.no_desktop:
                    build_desktop()
    except Exception as exc:  # noqa: BLE001
        print("\n[FAILED] %s" % exc, file=sys.stderr, flush=True)
        return 1

    step("全部完成")
    print("  自有仓库：%s (%s)" % (args.repo, (fork_sha[:12] if fork_sha else "未同步")))
    print("  上游提交：%s" % (upstream_sha[:12] if upstream_sha else "—"))
    print("  APK：%s" % (APK_OUT if not args.skip_build and not args.dry_run else "（本次跳过构建）"))
    print("  桌面程序：%s" % (DESKTOP_OUT if not args.skip_build and not args.no_desktop
                            and not args.dry_run else "（本次跳过构建）"))
    print("  总耗时：%.1f 秒" % (time.time() - t0), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
