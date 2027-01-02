#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
云端自动同步上游 → 覆盖自有仓库 → 应用数值补丁
==============================================
供 GitHub Actions（.github/workflows/auto-patch.yml）定时调用，也可本机直接运行。

与 GitHub 网页「Sync fork」的区别：
  * 网页 Sync fork 做三方合并，自有仓库含数值补丁时必然报合并冲突。
  * 本脚本以上游最新文件树为底，直接重建完整 tree 并 force 覆盖 main，
    在同一个原子提交里完成「上游最新代码 + 数值补丁」，不会出现冲突，
    手机热更新也不会抓到未打补丁的中间状态。

关键设计：
  * 排除上游 .github/ 与自有自动化脚本（update_apk.py / 数值调整.py / auto_patch_fork.py），
    保留自有仓库现有文件，因此内置 GITHUB_TOKEN 即可推送，无需 PAT
    （GITHUB_TOKEN 不允许修改 workflow 文件）。
  * 通过 .ro-patch-meta.json 记录 upstreamCommit / rulesSha256 / contentDigest，
    上游与数值规则都没变时直接退出，不产生空提交，手机不会误报更新。
  * 补丁规则失配或关键数值标记缺失时立即中止，绝不把坏代码推上 main。

用法：
  python auto_patch_fork.py --bootstrap         首次安装工作流与脚本到自有仓库 main
  python auto_patch_fork.py                     立即执行一次同步 + 补丁覆盖
  python auto_patch_fork.py --dry-run           只计算补丁结果，不推送
  python auto_patch_fork.py --config 数值配置.json
"""

import argparse
import base64
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import update_apk as U

BOOTSTRAP_FILES = (
    ".github/workflows/auto-patch.yml",
    "auto_patch_fork.py",
    "update_apk.py",
    "数值调整.py",
)


def digest_entries(entries, skip=()):
    """对文件树内容做指纹，用于检测自有仓库是否被手工改动。"""
    items = sorted((p, e["sha"]) for p, e in entries.items() if p not in skip)
    return hashlib.sha256(json.dumps(items, ensure_ascii=False).encode("utf-8")).hexdigest()


def read_meta(f_api, fork_tree, token):
    entry = next((e for e in fork_tree["tree"]
                  if e["path"] == U.PATCH_META and e.get("type") == "blob"), None)
    if not entry:
        return {}
    try:
        blob = U.api_request("GET", f_api + "/git/blobs/" + entry["sha"], token=token)
        return json.loads(base64.b64decode(blob["content"]).decode("utf-8"))
    except Exception as exc:
        print("读取现有 .ro-patch-meta.json 失败（按首次同步处理）：%s" % exc, flush=True)
        return {}


def summary(text):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(text + "\n")
        except OSError:
            pass


def bootstrap(token, f_api, fork_head, branch, dry_run=False):
    """把工作流与自动化脚本提交到自有仓库 main，不改动任何游戏文件。"""
    root = Path(__file__).resolve().parent
    fork_tree = U.api_request(
        "GET", f_api + "/git/trees/" + fork_head + "?recursive=1", token=token, timeout=120
    )
    existing = {e["path"]: e["sha"] for e in fork_tree["tree"] if e.get("type") == "blob"}
    entries = []
    for rel in BOOTSTRAP_FILES:
        path = root / rel
        if not path.is_file():
            raise RuntimeError("缺少引导文件：%s" % path)
        data = path.read_bytes()
        blob = U.api_request("POST", f_api + "/git/blobs", {
            "content": base64.b64encode(data).decode("ascii"), "encoding": "base64"
        }, token=token)
        print("  准备提交：%s（%d 字节）" % (rel, len(data)), flush=True)
        if existing.get(rel) != blob["sha"]:
            entries.append({"path": rel, "mode": "100644", "type": "blob", "sha": blob["sha"]})
    if not entries:
        print("工作流与自动化脚本已是最新，无需提交。", flush=True)
        return 0
    if dry_run:
        print("[dry-run] 将提交 %d 个文件到 %s（未推送）" % (len(entries), branch), flush=True)
        return 0
    head_commit = U.api_request("GET", f_api + "/git/commits/" + fork_head, token=token)
    new_tree = U.api_request("POST", f_api + "/git/trees", {
        "base_tree": head_commit["tree"]["sha"], "tree": entries
    }, token=token)
    commit = U.api_request("POST", f_api + "/git/commits", {
        "message": "Add auto sync & patch workflow and scripts (%d files)" % len(entries),
        "tree": new_tree["sha"],
        "parents": [fork_head],
    }, token=token)
    U.api_request("PATCH", f_api + "/git/refs/heads/" + branch, {
        "sha": commit["sha"], "force": False
    }, token=token)
    print("已提交到自有仓库 main：%s" % commit["sha"][:12], flush=True)
    summary("已安装自动同步工作流与脚本，提交 `%s`。\n\n下一步：在 Actions 页面启用 **Auto Sync & Patch**，并禁用上游自带的 **Auto Sync**。" % commit["sha"][:12])
    return 0


def main():
    ap = argparse.ArgumentParser(description="自动同步上游并覆盖自有仓库（含数值补丁）")
    ap.add_argument("--config", default=None, help="自定义数值配置，默认取 数值调整.py 的 MY_PRESET")
    ap.add_argument("--upstream", default=U.UPSTREAM_REPO)
    ap.add_argument("--fork", default=U.FORK_REPO)
    ap.add_argument("--branch", default=U.BRANCH)
    ap.add_argument("--dry-run", action="store_true", help="只计算补丁结果，不推送仓库")
    ap.add_argument("--bootstrap", action="store_true",
                    help="仅把工作流与自动化脚本提交到自有仓库 main（不改游戏文件）")
    ap.add_argument("--merge-history", action="store_true",
                    help="即使内容已最新也重新提交一次，把上游历史并入父提交")
    args = ap.parse_args()

    token = U.github_token()
    u_owner, u_repo = U.parse_repo(args.upstream)
    f_owner, f_repo = U.parse_repo(args.fork)
    u_api = "/repos/%s/%s" % (u_owner, u_repo)
    f_api = "/repos/%s/%s" % (f_owner, f_repo)

    print("上游：%s  自有仓库：%s  分支：%s" % (args.upstream, args.fork, args.branch), flush=True)
    fork_head = U.api_request("GET", f_api + "/commits/" + args.branch, token=token)["sha"]

    if args.bootstrap:
        return bootstrap(token, f_api, fork_head, args.branch, args.dry_run)

    upstream_sha = U.api_request("GET", u_api + "/commits/" + args.branch, token=token)["sha"]
    upstream_tree = U.api_request(
        "GET", u_api + "/git/trees/" + upstream_sha + "?recursive=1", token=token, timeout=120
    )
    fork_tree = U.api_request(
        "GET", f_api + "/git/trees/" + fork_head + "?recursive=1", token=token, timeout=120
    )
    if upstream_tree.get("truncated") or fork_tree.get("truncated"):
        raise RuntimeError("GitHub 文件树不完整（truncated），请重试")

    # 上游游戏文件树（排除自有工具与工作流）
    tree_entries = {
        e["path"]: e for e in upstream_tree["tree"]
        if e.get("type") == "blob" and not U.is_own_tool(e["path"])
    }
    # 自有仓库当前游戏文件树（排除自有工具与补丁元数据）
    fork_entries = {
        e["path"]: e for e in fork_tree["tree"]
        if e.get("type") == "blob" and not U.is_own_tool(e["path"])
        and e["path"] != U.PATCH_META
    }
    fork_digest = digest_entries(fork_entries)

    rules, rules_digest = U.export_rules(args.config)
    last_meta = read_meta(f_api, fork_tree, token)
    if (not args.merge_history
            and last_meta.get("upstreamCommit") == upstream_sha
            and last_meta.get("rulesSha256") == rules_digest
            and last_meta.get("contentDigest") == fork_digest):
        print("自有仓库已是最新：上游 %s + 数值规则 %s，无需提交。" % (
            upstream_sha[:12], rules_digest[:12]), flush=True)
        summary("自有仓库已是最新，未产生新提交。上游 `%s`。" % upstream_sha[:12])
        return 0

    print("上游提交 %s，自有仓库 %s；开始生成补丁（%d 条规则）" % (
        upstream_sha[:12], fork_head[:12], len(rules)), flush=True)
    target_files = sorted({r["file"] for r in rules})
    raw_u = "https://raw.githubusercontent.com/%s/%s/%s" % (u_owner, u_repo, upstream_sha)
    patched = {}
    for name in target_files:
        rel = U.resolve_patch_path(name, tree_entries)
        e = tree_entries.get(rel)
        if e is None:
            raise RuntimeError("上游缺少补丁目标文件：%s" % rel)
        data = U.http_get("%s/%s" % (raw_u, urllib.parse.quote(rel, safe="/")), timeout=90, retries=3)
        if U.blob_sha(data) != e["sha"]:
            raise RuntimeError("上游文件校验失败：%s" % rel)
        patched[rel] = U.apply_rules(rel, data.decode("utf-8"), rules).encode("utf-8")
        print("  已生成补丁文件：%s（%d → %d 字节）" % (rel, len(data), len(patched[rel])), flush=True)

    # 关键数值标记校验：校验失败绝不推送
    main_js = patched.get(U.resolve_patch_path("main-B5fPZH1M.js", tree_entries), b"").decode("utf-8", "replace")
    soul_js = patched.get(U.resolve_patch_path("soul_linker-JI7_ZzFw.js", tree_entries), b"").decode("utf-8", "replace")
    for text, marker in ((soul_js, "iU=96"), (soul_js, "zenyMult:10"),
                         (main_js, "const s=t*10*this.baseMult*"),
                         (main_js, "if (false && current.length")):
        if marker not in text:
            raise RuntimeError("数值校验失败：补丁后代码缺少标记 %s，已中止" % marker)

    # 以自有仓库当前 tree 为 base，仅提交差异条目（含删除上游已移除的文件），
    # 既能真正覆盖对齐上游，又避免提交 13000+ 条目的大请求体触发 GitHub 502
    target = {rel: (e["mode"], e["sha"]) for rel, e in tree_entries.items()}
    for rel, content in sorted(patched.items()):
        blob = U.api_request("POST", f_api + "/git/blobs", {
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

    final_digest = digest_entries({p: {"sha": sha} for p, (_, sha) in target.items()})
    meta = {
        "upstreamCommit": upstream_sha,
        "rulesSha256": rules_digest,
        "rulesVersion": 2,
        "ruleCount": len(rules),
        "contentDigest": final_digest,
        "patchedBy": "auto_patch_fork.py",
        "patchedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    meta_bytes = (json.dumps(meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    meta_blob = U.api_request("POST", f_api + "/git/blobs", {
        "content": base64.b64encode(meta_bytes).decode("ascii"), "encoding": "base64"
    }, token=token)
    ops[U.PATCH_META] = {"path": U.PATCH_META, "mode": "100644", "type": "blob", "sha": meta_blob["sha"]}

    own_files = [e for e in fork_tree["tree"]
                 if e.get("type") == "blob" and U.is_own_tool(e["path"])]
    print("差异条目 %d 个（补丁 %d 个，保留自有工具/工作流 %d 个）" % (
        len(ops), len(patched), len(own_files)), flush=True)
    if args.dry_run:
        print("[dry-run] 未推送仓库", flush=True)
        summary("[dry-run] 上游 `%s`，补丁 %d 个，未推送。" % (upstream_sha[:12], len(patched)))
        return 0

    head_commit = U.api_request("GET", f_api + "/git/commits/" + fork_head, token=token)
    new_tree = U.api_request("POST", f_api + "/git/trees", {
        "base_tree": head_commit["tree"]["sha"], "tree": list(ops.values())
    }, token=token)
    # 第二父提交指向上游，把上游历史纳入自有仓库：网页不再显示「落后 N 个提交」，
    # 也不会再触发 Sync fork 冲突；tree 仍由上面的「上游 + 数值补丁」决定
    parents = [fork_head] if fork_head == upstream_sha else [fork_head, upstream_sha]
    commit = U.api_request("POST", f_api + "/git/commits", {
        "message": "Auto sync upstream %s + apply stats patch (%d rules)" % (upstream_sha[:12], len(rules)),
        "tree": new_tree["sha"],
        "parents": parents,
    }, token=token)
    U.api_request("PATCH", f_api + "/git/refs/heads/" + args.branch, {
        "sha": commit["sha"], "force": True
    }, token=token)

    U.CACHE.mkdir(parents=True, exist_ok=True)
    (U.CACHE / "last-fork-push.json").write_text(json.dumps({
        "forkCommit": commit["sha"], "upstreamCommit": upstream_sha,
        "rulesSha256": rules_digest, "pushedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    print("已覆盖自有仓库 main：%s（上游 %s）" % (commit["sha"][:12], upstream_sha[:12]), flush=True)
    summary("已自动同步并覆盖 `main`：%s\n\n- 上游：`%s`\n- 自有仓库提交：`%s`\n- 补丁文件：%d 个 / 规则 %d 条\n- 自有 `.github/` 已保留，不受上游覆盖" % (
        commit["sha"][:12], upstream_sha, commit["sha"], len(patched), len(rules)))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except urllib.error.HTTPError as exc:
        print("GitHub API 错误：%s %s" % (exc.code, exc.read().decode("utf-8", "replace")[:500]), flush=True)
        sys.exit(1)
    except Exception as exc:
        print("自动同步失败：%s" % exc, flush=True)
        sys.exit(1)
