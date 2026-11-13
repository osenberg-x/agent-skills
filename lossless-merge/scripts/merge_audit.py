#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""merge_audit.py — 证明一次分支合并没有丢掉源分支的改动。

只读。只依赖 Python 标准库。支持 git 与 svn。

用法
----
    python merge_audit.py --source feature/x --target develop
    python merge_audit.py --source feature/x --target develop --format md --out audit.md
    python merge_audit.py --source ^/branches/x --target . --vcs svn

    合并前跑：输出这次合并会带入哪些提交、哪些文件会被整体覆盖。
    合并后跑（git 需处于合并中或已产生合并提交）：执行内容断言。

判据
----
    A 类  源分支改过、目标分支没碰  → 合并后必须与源分支完全一致
    B 类  目标分支改过、源分支没碰  → 合并后必须与合并前的目标分支完全一致
    C 类  两边都改过                → 无法机械判定，标出「是否整文件取了一边」

退出码
------
    0  全部通过
    1  有断言失败，或存在未解决的冲突
    2  无法判定（仓库、分支或工作区状态不满足前提）
"""

import argparse
import hashlib
import os
import subprocess
import sys
import xml.etree.ElementTree as ET


US = "\x1f"


class CannotJudge(Exception):
    pass


# ---------------------------------------------------------------- 基础工具


def decode(raw):
    if isinstance(raw, str):
        return raw
    return raw.decode("utf-8", errors="replace")


def run(cmd, cwd=None, allow_fail=False):
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True)
    except FileNotFoundError:
        # 没有 svn 客户端的机器上仍要能审计 git 仓库（反之亦然）。
        # allow_fail 的调用方只是「探测」，不是「依赖」，缺命令按失败处理即可。
        if allow_fail:
            return subprocess.CompletedProcess(
                cmd, 127, b"", ("找不到命令：%s" % cmd[0]).encode("utf-8")
            )
        raise CannotJudge("找不到命令：%s（是否装了 git / svn 客户端？）" % cmd[0])
    if p.returncode != 0 and not allow_fail:
        raise CannotJudge(
            "命令失败（退出码 %d）：%s\n%s"
            % (p.returncode, " ".join(cmd), decode(p.stderr).strip())
        )
    return p


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------- VCS 判定


def detect_vcs(repo):
    """返回 (vcs, root, note)。两条都命中时以 git 为准，但把冲突写进 note。"""
    note = ""
    git_root = None
    p = run(["git", "-C", repo, "rev-parse", "--show-toplevel"], allow_fail=True)
    if p.returncode == 0:
        git_root = decode(p.stdout).strip()

    svn_root = None
    p = run(["svn", "info", "--show-item", "wc-root", repo], allow_fail=True)
    if p.returncode == 0 and decode(p.stdout).strip():
        svn_root = decode(p.stdout).strip()
    else:
        # svn < 1.9 没有 --show-item
        p = run(["svn", "info", repo], allow_fail=True)
        if p.returncode == 0:
            for line in decode(p.stdout).splitlines():
                if line.startswith("Working Copy Root Path:"):
                    svn_root = line.split(":", 1)[1].strip()
                elif line.startswith("URL:"):
                    pass

    if git_root and svn_root:
        note = (
            "同时命中 git 与 svn：git=%s，svn=%s。"
            "请确认要合并的分支属于哪一个仓库；本脚本按 git 处理。" % (git_root, svn_root)
        )
        return "git", git_root, note
    if git_root:
        return "git", git_root, note
    if svn_root:
        return "svn", svn_root, note
    raise CannotJudge(
        "在 %s 下既不在 git 仓库也不在 svn 工作副本里。用 --repo 指定仓库路径。" % repo
    )


# ---------------------------------------------------------------- git 后端


def git_tree(root, rev):
    """返回 {path: (type, blob_or_commit)}，一次命令覆盖整棵树。"""
    p = run(["git", "-C", root, "ls-tree", "-r", "-z", "--full-tree", rev])
    out = decode(p.stdout)
    tree = {}
    for rec in out.split("\0"):
        if not rec:
            continue
        meta, _, path = rec.partition("\t")
        parts = meta.split()
        if len(parts) < 3:
            continue
        tree[path] = (parts[1], parts[2])
    return tree


def git_index(root):
    """暂存区快照：返回 (stage0 的 {path: (mode, sha)}, 未解决冲突的路径集合)。

    合并中时 HEAD 仍是目标分支，合并结果只在暂存区里——断言必须比暂存区，
    比 HEAD 会把每一个合进来的文件都报成失败。
    """
    p = run(["git", "-C", root, "ls-files", "-s", "-z"])
    entries, unmerged = {}, set()
    for rec in decode(p.stdout).split("\0"):
        if not rec:
            continue
        meta, _, path = rec.partition("\t")
        parts = meta.split()
        if len(parts) < 3:
            continue
        mode, sha, stage = parts[0], parts[1], parts[2]
        if stage == "0":
            entries[path] = (mode, sha)
        else:
            unmerged.add(path)
            entries.pop(path, None)
    return entries, unmerged


def git_changes(root, base, rev):
    """相对 base 的改动：{path: status}。关闭重命名检测，改名即 D + A。"""
    p = run(
        [
            "git", "-C", root, "diff", "--name-status", "--no-renames", "-z",
            base, rev,
        ]
    )
    fields = [x for x in decode(p.stdout).split("\0") if x]
    changes = {}
    i = 0
    while i + 1 < len(fields):
        status = fields[i]
        path = fields[i + 1]
        changes[path] = status
        i += 2
    return changes


def git_commits(root, rng):
    p = run(["git", "-C", root, "log", "--format=%H" + US + "%P" + US + "%s", rng])
    out = []
    for line in decode(p.stdout).splitlines():
        if not line.strip():
            continue
        parts = line.split(US)
        if len(parts) < 3:
            continue
        sha, parents, subject = parts[0], parts[1], parts[2]
        out.append(
            {
                "sha": sha,
                "short": sha[:8],
                "is_merge": len(parents.split()) > 1,
                "subject": subject,
            }
        )
    return out


def git_cherry(root, target, source):
    """{sha: True/False}，True 表示已有等价补丁（- 前缀）。"""
    p = run(["git", "-C", root, "cherry", "-v", target, source], allow_fail=True)
    result = {}
    if p.returncode != 0:
        return None
    for line in decode(p.stdout).splitlines():
        line = line.strip()
        if not line:
            continue
        mark = line[0]
        rest = line[1:].strip()
        sha = rest.split()[0] if rest else ""
        if sha:
            result[sha] = mark == "-"
    return result


def svn_url_of(root, spec):
    """接受：完整 URL、^/ 相对地址、工作副本内路径、仓库根相对路径（branches/feat）。"""
    if spec.startswith(("http://", "https://", "svn://", "svn+ssh://", "file://", "^/")):
        return spec
    p = run(["svn", "info", "--show-item", "url", spec], cwd=root, allow_fail=True)
    if p.returncode == 0 and decode(p.stdout).strip():
        return decode(p.stdout).strip()
    cand = "^/" + spec.lstrip("/")
    p = run(["svn", "info", "--show-item", "url", cand], cwd=root, allow_fail=True)
    if p.returncode == 0 and decode(p.stdout).strip():
        return decode(p.stdout).strip()
    raise CannotJudge(
        "无法把 %r 解析成 svn 地址。传仓库 URL、^/branches/x，或工作副本里的路径。" % spec
    )


def svn_mergeinfo(root, url, kind):
    p = run(["svn", "mergeinfo", "--show-revs", kind, url], cwd=root, allow_fail=True)
    if p.returncode != 0:
        return None, decode(p.stderr).strip()
    revs = [x.strip() for x in decode(p.stdout).splitlines() if x.strip()]
    return revs, ""


def is_conflict_artifact(path):
    """svn 解决冲突时生成的三份副本（.working / .merge-left / .rOLD 等）。"""
    name = os.path.basename(path)
    return (
        name.endswith((".working", ".mine", ".rOLD", ".rNEW"))
        or ".merge-left." in name
        or ".merge-right." in name
    )


def svn_status(root):
    """用 --xml，避免中文路径与列位置解析出错。"""
    p = run(["svn", "status", "--xml"], cwd=root)
    tree = ET.fromstring(decode(p.stdout))
    items = []
    for entry in tree.iter("entry"):
        path = entry.get("path")
        wc = entry.find("wc-status")
        if wc is None:
            continue
        items.append(
            {
                "path": path,
                "item": wc.get("item", ""),
                "props": wc.get("props", ""),
                "tree": wc.get("tree-conflicted", "false") == "true",
                "content": wc.get("item", "") == "conflicted",
            }
        )
    return items


# ---------------------------------------------------------------- 结果装配


def classify(src_changes, tgt_changes):
    only_src = {p: s for p, s in src_changes.items() if p not in tgt_changes}
    only_tgt = {p: s for p, s in tgt_changes.items() if p not in src_changes}
    both = {p: (src_changes[p], tgt_changes[p]) for p in src_changes if p in tgt_changes}
    return only_src, only_tgt, both


def build_report_git(opts, root, notes):
    rep = {"vcs": "git", "root": root, "notes": notes, "failures": [], "warnings": []}

    ver = run(["git", "--version"], allow_fail=True)
    rep["vcs_version"] = decode(ver.stdout).strip().replace("git version ", "git ")
    if getattr(opts, "expect_diff", None):
        rep["warnings"].append(
            "--expect-diff 在 git 下被忽略：A 类断言是全流程最强的证据，不接受豁免。"
            "确实有意与源分支不同的文件，请写进报告的冲突决策表。"
        )

    for key, ref in (("source_sha", opts.source), ("target_sha", opts.target)):
        p = run(["git", "-C", root, "rev-parse", "--verify", ref + "^{commit}"], allow_fail=True)
        if p.returncode != 0:
            raise CannotJudge("分支/提交不存在：%s" % ref)
        rep[key] = decode(p.stdout).strip()[:8]

    head = decode(run(["git", "-C", root, "rev-parse", "HEAD"]).stdout).strip()
    target_sha = decode(
        run(["git", "-C", root, "rev-parse", opts.target + "^{commit}"]).stdout
    ).strip()
    source_sha = decode(
        run(["git", "-C", root, "rev-parse", opts.source + "^{commit}"]).stdout
    ).strip()
    # worktree 与 submodule 里 .git 是文件不是目录，拼 ".git/MERGE_HEAD" 恒不存在，
    # 会把「合并中」误判成「合并前」，跳过全部断言后给出「通过」。
    p = run(["git", "-C", root, "rev-parse", "--git-path", "MERGE_HEAD"], allow_fail=True)
    merge_head_path = decode(p.stdout).strip() if p.returncode == 0 else ""
    if merge_head_path and not os.path.isabs(merge_head_path):
        merge_head_path = os.path.join(root, merge_head_path)
    merge_head = bool(merge_head_path) and os.path.exists(merge_head_path)
    head_parents = decode(
        run(["git", "-C", root, "rev-list", "--parents", "-n", "1", "HEAD"]).stdout
    ).split()

    rep["head"] = head[:8]
    if merge_head:
        rep["stage"] = "merging"
    elif len(head_parents) > 2:
        rep["stage"] = "merged-committed"
    else:
        rep["stage"] = "pre-merge"

    # 比较基准：合并一旦提交，目标分支就包含了源分支，分叉点会漂到源分支头部，
    # A 类文件集合随之变成空集——审计会把「丢了改动」判成通过。
    # 合并提交的第一个父正好是「目标分支在合并前的状态」，用它当基准才成立。
    if rep["stage"] == "merged-committed":
        compare_target = head_parents[1]
    else:
        compare_target = target_sha
    rep["compare_target"] = compare_target[:8]

    base = decode(
        run(["git", "-C", root, "merge-base", compare_target, opts.source]).stdout
    ).strip()
    rep["base"] = base[:8]

    if rep["stage"] == "pre-merge" and head != target_sha:
        rep["warnings"].append(
            "当前 HEAD（%s）不是目标分支 %s（%s）。审计对象可能对不上。"
            % (head[:8], opts.target, target_sha[:8])
        )

    already = run(
        ["git", "-C", root, "merge-base", "--is-ancestor", source_sha, target_sha],
        allow_fail=True,
    )
    rep["already_merged"] = already.returncode == 0
    if rep["already_merged"] and rep["stage"] == "pre-merge":
        rep["warnings"].append(
            "目标分支 %s 已包含源分支 %s 的全部历史：这次合并会是空操作。"
            "确认源分支是否还有未推送的提交，或是否合错了方向。"
            % (opts.target, opts.source)
        )

    rep["commits"] = git_commits(root, "%s..%s" % (compare_target, opts.source))
    rep["cherry"] = git_cherry(root, compare_target, opts.source)

    src_changes = git_changes(root, base, opts.source)
    tgt_changes = git_changes(root, base, compare_target)
    only_src, only_tgt, both = classify(src_changes, tgt_changes)
    rep["only_src"], rep["only_tgt"], rep["both"] = only_src, only_tgt, both

    unmerged = decode(
        run(
            ["git", "-C", root, "diff", "--name-only", "--diff-filter=U", "-z"],
            allow_fail=True,
        ).stdout
    )
    rep["unmerged"] = [x for x in unmerged.split("\0") if x]
    if rep["unmerged"]:
        rep["failures"].append(
            "%d 个文件冲突未解决：%s" % (len(rep["unmerged"]), "、".join(rep["unmerged"][:10]))
        )

    untracked = decode(
        run(["git", "-C", root, "ls-files", "--others", "--exclude-standard", "-z"]).stdout
    )
    rep["untracked"] = [x for x in untracked.split("\0") if x]
    # 报告文件本身就是脚本写出来的，列进「未跟踪」只会训练人忽略这一段
    out = getattr(opts, "out", None)
    if out:
        try:
            rel_out = os.path.relpath(os.path.abspath(out), root).replace(os.sep, "/")
            rep["untracked"] = [x for x in rep["untracked"] if x != rel_out]
        except ValueError:
            pass

    # ---- 内容断言
    # 合并中：比暂存区（即将提交的内容）。已提交：比 HEAD。合并前：不比。
    sources = {"source": opts.source, "target": compare_target}
    trees = {k: git_tree(root, v) for k, v in sources.items()}
    if rep["stage"] == "merging":
        entries, unmerged_index = git_index(root)
        trees["result"] = {
            p: (("blob" if m != "160000" else "commit"), s) for p, (m, s) in entries.items()
        }
    else:
        unmerged_index = set()
        trees["result"] = git_tree(root, head)

    def blob(which, path):
        node = trees[which].get(path)
        if node is None or node[0] != "blob":
            return None
        return node[1]

    rep["assertions"] = []
    rep["pending"] = []
    if rep["stage"] != "pre-merge":
        for path, status in sorted(only_src.items()):
            if path in unmerged_index:
                rep["pending"].append((path, "A", "冲突未解决，暂不判定"))
                continue
            if status == "D":
                ok = blob("result", path) is None
                rep["assertions"].append(
                    (path, "A", ok, "已删除" if ok else "源分支删除了它，合并后仍然存在")
                )
                continue
            got, want = blob("result", path), blob("source", path)
            ok = got is not None and got == want
            rep["assertions"].append(
                (
                    path,
                    "A",
                    ok,
                    "与源分支一致" if ok else ("合并后内容与源分支不同" if got else "合并后文件缺失"),
                )
            )

        for path, status in sorted(only_tgt.items()):
            if path in unmerged_index:
                continue
            if status == "D":
                ok = blob("result", path) is None
                rep["assertions"].append(
                    (path, "B", ok, "已删除" if ok else "目标分支删除了它，合并后仍然存在")
                )
                continue
            got, want = blob("result", path), blob("target", path)
            ok = got is not None and got == want
            rep["assertions"].append(
                (path, "B", ok, "与合并前的目标分支一致" if ok else "合并后内容偏离目标分支")
            )

        for path in sorted(both):
            if path in unmerged_index:
                rep["pending"].append((path, "C", "冲突未解决，暂不判定"))
                continue
            r, s, t = blob("result", path), blob("source", path), blob("target", path)
            if r is not None and r == s and s != t:
                rep["warnings"].append("%s：整文件取了源分支一侧，需在冲突决策表里给理由" % path)
            elif r is not None and r == t and s != t:
                rep["warnings"].append("%s：整文件取了目标分支一侧，需在冲突决策表里给理由" % path)

        if rep["stage"] == "merging":
            dirty = decode(
                run(["git", "-C", root, "diff", "--name-only", "-z"], allow_fail=True).stdout
            )
            dirty = [x for x in dirty.split("\0") if x and x not in set(rep["unmerged"])]
            if dirty:
                rep["warnings"].append(
                    "工作区与暂存区不一致：审计对象是暂存区（git add 之后的内容），"
                    "提交前会丢掉未暂存的改动（%d 个文件）。" % len(dirty)
                )

    failed = [a for a in rep["assertions"] if not a[2]]
    if failed:
        rep["failures"].append("%d 项内容断言失败（A/B 类文件与预期不一致）" % len(failed))

    return rep


def build_report_svn(opts, root, notes):
    rep = {"vcs": "svn", "root": root, "notes": notes, "failures": [], "warnings": []}

    ver = run(["svn", "--version", "--quiet"], allow_fail=True)
    rep["vcs_version"] = "svn " + decode(ver.stdout).strip()

    src_url = svn_url_of(root, opts.source)
    rep["source_url"] = src_url
    rep["target_url"] = svn_url_of(root, opts.target)

    eligible, err = svn_mergeinfo(root, src_url, "eligible")
    if eligible is None:
        rep["warnings"].append("取 mergeinfo eligible 失败：%s" % err)
        rep["eligible"] = []
    else:
        rep["eligible"] = eligible
    merged, _ = svn_mergeinfo(root, src_url, "merged")
    rep["merged_revs"] = merged or []

    items = svn_status(root)
    rep["status"] = items
    rep["conflicts"] = [i for i in items if i["content"]]
    rep["tree_conflicts"] = [i for i in items if i["tree"]]
    rep["unversioned"] = [
        i for i in items if i["item"] == "unversioned" and not is_conflict_artifact(i["path"])
    ]
    rep["artifacts"] = [
        i for i in items if i["item"] == "unversioned" and is_conflict_artifact(i["path"])
    ]
    rep["missing"] = [i for i in items if i["item"] == "missing"]

    if rep["conflicts"]:
        rep["failures"].append(
            "%d 个文件内容冲突未解决：%s"
            % (len(rep["conflicts"]), "、".join(i["path"] for i in rep["conflicts"][:10]))
        )
    if rep["tree_conflicts"]:
        rep["failures"].append(
            "%d 个树冲突未解决：%s"
            % (
                len(rep["tree_conflicts"]),
                "、".join(i["path"] for i in rep["tree_conflicts"][:10]),
            )
        )

    # 合并后的内容比对：目标侧没改过的文件，合并后应当等于源分支。
    # svn 无法机械区分「源分支改过」与「两边都改过」，所以差异清单是「需要理由」的清单，
    # 用 --expect-diff 声明哪些差异是有意的，没声明的差异才算失败。
    rep["content_diff"] = []
    touched = [
        i for i in items if i["item"] in ("modified", "added") and not i["content"]
    ]
    for item in touched:
        abspath = item["path"]
        if not os.path.isabs(abspath):
            abspath = os.path.join(root, abspath)
        if not os.path.isfile(abspath):
            continue
        rel = os.path.relpath(abspath, root).replace(os.sep, "/")
        p = run(["svn", "cat", "%s/%s@HEAD" % (src_url.rstrip("/"), rel)], cwd=root, allow_fail=True)
        if p.returncode != 0:
            rep["content_diff"].append((rel, "源分支上不存在该文件（可能是本地新增）"))
            continue
        remote = hashlib.sha256(p.stdout).hexdigest()
        if remote != sha256_file(abspath):
            rep["content_diff"].append((rel, "与源分支内容不同"))

    for item in [i for i in items if i["item"] == "deleted"]:
        abspath = item["path"]
        if not os.path.isabs(abspath):
            abspath = os.path.join(root, abspath)
        rel = os.path.relpath(abspath, root).replace(os.sep, "/")
        p = run(["svn", "cat", "%s/%s@HEAD" % (src_url.rstrip("/"), rel)], cwd=root, allow_fail=True)
        if p.returncode == 0:
            rep["content_diff"].append((rel, "合并删除了该文件，但源分支上仍然存在"))

    # 未版本化路径若在源分支上存在，说明合并「跳过」了它。
    # 实测：本地同名未跟踪文件会挡路，svn 只在摘要里打一行 Skipped paths，
    # 不产生任何冲突，svn status 只剩 ?，svn diff 无痕迹 —— 源分支的新文件就此丢失。
    rep["blocked"] = []
    for item in rep["unversioned"]:
        abspath = item["path"]
        if not os.path.isabs(abspath):
            abspath = os.path.join(root, abspath)
        rel = os.path.relpath(abspath, root).replace(os.sep, "/")
        p = run(["svn", "cat", "%s/%s@HEAD" % (src_url.rstrip("/"), rel)], cwd=root, allow_fail=True)
        if p.returncode == 0:
            rep["blocked"].append(rel)
    if rep["blocked"]:
        rep["failures"].append(
            "%d 个路径在源分支上存在、工作副本里却未版本化：合并跳过了它们"
            "（摘要里的 Skipped paths），或删除被静默执行：%s"
            % (len(rep["blocked"]), "、".join(rep["blocked"][:10]))
        )

    # 被跳过的路径不会因为重跑 svn merge 而补上：mergeinfo 已经把那个 revision
    # 记成「已合并」，第二次 merge 只更新属性（G），文件依然不在。
    # 所以必须拿源分支的文件清单对一遍，否则这种丢失在状态里彻底隐形。
    rep["missing_from_source"] = []
    try:
        wc_url = decode(
            run(["svn", "info", "--show-item", "url", "."], cwd=root).stdout
        ).strip()
    except CannotJudge:
        wc_url = ""
    if wc_url and wc_url.rstrip("/") == rep["target_url"].rstrip("/"):
        p = run(["svn", "ls", "-R", "%s@HEAD" % src_url.rstrip("/")], cwd=root, allow_fail=True)
        if p.returncode == 0:
            known = set()
            for item in items:
                abspath = item["path"]
                if not os.path.isabs(abspath):
                    abspath = os.path.join(root, abspath)
                known.add(os.path.relpath(abspath, root).replace(os.sep, "/"))
            for line in decode(p.stdout).splitlines():
                name = line.strip()
                if not name or name.endswith("/"):
                    continue  # 目录不比
                if name in known:
                    continue  # 状态里已有的，前面几条检查负责
                if not os.path.exists(os.path.join(root, name)):
                    rep["missing_from_source"].append(name)
                    rep["content_diff"].append((name, "源分支上存在，工作副本里没有"))
    else:
        # 目标不是工作副本根时路径对不上，这项检查只能跳过 —— 但要说出来，
        # 静默跳过等于让人以为查过了。
        rep["warnings"].append(
            "目标路径不是工作副本根目录（%s），跳过「源分支文件清单」比对："
            "被跳过的路径查不出来。换到工作副本根再跑一次。" % (wc_url or "未知")
        )

    explained = set()
    unexplained = []
    for path, why in rep["content_diff"]:
        if path in opts.expect_diff:
            explained.add(path)
        else:
            unexplained.append((path, why))
    rep["diff_explained"] = explained
    rep["diff_unexplained"] = unexplained
    if unexplained:
        rep["failures"].append(
            "%d 个文件与源分支不一致且未声明理由：%s（确认是有意的，用 --expect-diff 声明）"
            % (len(unexplained), "、".join(p for p, _ in unexplained[:10]))
        )

    return rep


# ---------------------------------------------------------------- 输出


def print_text(rep, opts):
    w = sys.stdout.write
    w("=" * 72 + "\n")
    w("合并审计：%s → %s\n" % (opts.source, opts.target))
    w("=" * 72 + "\n")
    w("版本控制：%s\n" % rep.get("vcs_version", ""))
    w("仓库根：%s\n" % rep["root"])
    if rep.get("notes"):
        w("注意：%s\n" % rep["notes"])
    w("\n")

    if rep["vcs"] == "git":
        w("阶段：%s\n" % {
            "pre-merge": "合并前（只预估，不做内容断言）",
            "merging": "合并中，未提交",
            "merged-committed": "已产生合并提交",
        }[rep["stage"]])
        w("源 %s @ %s   目标 %s @ %s\n" % (
            opts.source, rep["source_sha"], opts.target, rep["target_sha"]))
        w("比较基准 %s   分叉点 %s   HEAD %s\n" % (
            rep["compare_target"], rep["base"], rep["head"]))
        w("\n[1] 该合进来的提交：%d 个\n" % len(rep["commits"]))
        cherry = rep.get("cherry") or {}
        unaccounted = 0
        for c in rep["commits"]:
            tag = ""
            if cherry:
                if cherry.get(c["sha"]) is True:
                    tag = " [已有等价补丁]"
            mark = "  merge" if c["is_merge"] else "       "
            w("  %s%s %s%s\n" % (c["short"], mark, c["subject"][:70], tag))
        if cherry is None:
            w("  （git cherry 不可用，跳过补丁等价判定）\n")
    else:
        w("源 %s\n目标 %s\n" % (rep["source_url"], rep["target_url"]))
        w("\n[1] 合并记录\n")
        if rep["merged_revs"]:
            tail = rep["merged_revs"][-8:]
            w("  已记录合并：%d 条  %s%s\n" % (
                len(rep["merged_revs"]), " ".join(tail),
                "（只显示最近 8 条）" if len(rep["merged_revs"]) > 8 else ""))
        else:
            w("  已记录合并：0 条（没有 mergeinfo 记录，可能从没合过）\n")
        w("  仍待合并：%d 个%s\n" % (
            len(rep["eligible"]),
            "（合并完成后为 0 属正常，看上面一行）" if not rep["eligible"] else ""))
        for r in rep["eligible"][:40]:
            w("    %s\n" % r)
        if len(rep["eligible"]) > 40:
            w("    … 还有 %d 个\n" % (len(rep["eligible"]) - 40))

    if rep["vcs"] == "git":
        w("\n[2] 文件分类\n")
        w("  A 只源分支改过（合并后必须等于源）： %d\n" % len(rep["only_src"]))
        w("  B 只目标分支改过（合并后必须等于目标）： %d\n" % len(rep["only_tgt"]))
        w("  C 两边都改过（人看）： %d\n" % len(rep["both"]))
        if rep["both"] and rep["stage"] == "pre-merge":
            w("    " + "、".join(sorted(rep["both"])[:15]) + "\n")
            if len(rep["both"]) > 15:
                w("    … 还有 %d 个\n" % (len(rep["both"]) - 15))

        if rep["assertions"]:
            w("\n[3] 内容断言\n")
            for path, kind, ok, why in rep["assertions"]:
                w("  %s %-1s %s  %s\n" % ("PASS" if ok else "FAIL", kind, path, why))
        if rep.get("pending"):
            w("\n    待判定（冲突未解决）\n")
            for path, kind, why in rep["pending"]:
                w("      - %-1s %s  %s\n" % (kind, path, why))
    else:
        w("\n[2] 工作副本状态\n")
        w("  内容冲突：%d    树冲突：%d    未版本化：%d    缺失：%d\n" % (
            len(rep["conflicts"]), len(rep["tree_conflicts"]),
            len(rep["unversioned"]), len(rep["missing"])))
        for label, key in (("未版本化", "unversioned"), ("缺失", "missing")):
            if rep[key]:
                w("  %s：%s\n" % (label, "、".join(i["path"] for i in rep[key][:15])))
        if rep.get("artifacts"):
            w("  冲突副本 %d 个（解决冲突后应由 svn 清理）\n" % len(rep["artifacts"]))
        if rep.get("blocked"):
            w("  被跳过 / 被摘掉版本控制：%s\n" % "、".join(rep["blocked"][:15]))
        if rep["content_diff"]:
            w("\n[3] 与源分支内容不同（每条都要在冲突决策表里有一行理由）\n")
            for path, why in rep["content_diff"]:
                tag = "已声明" if path in rep.get("diff_explained", ()) else "未声明"
                w("  [%s] %s  %s\n" % (tag, path, why))

    if rep.get("untracked"):
        w("\n[4] 未跟踪文件（不在合并范围内，确认不是漏提交的源文件）\n")
        for p in rep["untracked"][:20]:
            w("  %s\n" % p)
        if len(rep["untracked"]) > 20:
            w("  … 还有 %d 个\n" % (len(rep["untracked"]) - 20))

    if rep["warnings"]:
        w("\n[警告] %d 条\n" % len(rep["warnings"]))
        for m in rep["warnings"]:
            w("  - %s\n" % m)

    w("\n" + "-" * 72 + "\n")
    if rep["failures"]:
        w("结论：不通过（%d 项）\n" % len(rep["failures"]))
        for m in rep["failures"]:
            w("  ! %s\n" % m)
    else:
        w("结论：通过\n")
        if rep["vcs"] == "git" and rep["stage"] == "pre-merge":
            w("  这是合并前的预估，内容断言要在合并后重跑。\n")
        if rep["vcs"] == "svn":
            w("  svn 端做了 revision 记录、冲突与「被跳过路径」三类检查；"
              "逐文件内容比对仍需人工确认上表。\n")
    w("-" * 72 + "\n")


def print_md(rep, opts):
    w = sys.stdout.write
    w("# 合并审计：%s → %s\n\n" % (opts.source, opts.target))
    w("- 版本控制：%s\n" % rep.get("vcs_version", ""))
    w("- 仓库：`%s`\n" % rep["root"])
    if rep.get("notes"):
        w("- 注意：%s\n" % rep["notes"])
    if rep["vcs"] == "git":
        w("- 源 `%s` @ %s\n- 目标 `%s` @ %s\n- 比较基准 %s\n- 分叉点 %s\n- HEAD %s（%s）\n\n" % (
            opts.source, rep["source_sha"], opts.target, rep["target_sha"],
            rep["compare_target"], rep["base"], rep["head"], rep["stage"]))
        w("## 该合进来的提交（%d）\n\n" % len(rep["commits"]))
        cherry = rep.get("cherry") or {}
        w("| 提交 | 类型 | 说明 |\n|---|---|---|\n")
        for c in rep["commits"]:
            kind = "merge" if c["is_merge"] else "commit"
            tag = "（已有等价补丁）" if cherry.get(c["sha"]) else ""
            w("| `%s` | %s | %s%s |\n" % (c["short"], kind, c["subject"].replace("|", "\\|")[:80], tag))
        w("\n## 文件分类\n\n")
        w("| 类别 | 数量 |\n|---|---|\n")
        w("| A 只源分支改过 | %d |\n| B 只目标分支改过 | %d |\n| C 两边都改过 | %d |\n\n" % (
            len(rep["only_src"]), len(rep["only_tgt"]), len(rep["both"])))
        if rep["assertions"]:
            w("## 内容断言\n\n| 结果 | 类别 | 文件 | 说明 |\n|---|---|---|---|\n")
            for path, kind, ok, why in rep["assertions"]:
                w("| %s | %s | `%s` | %s |\n" % ("PASS" if ok else "**FAIL**", kind, path, why))
            w("\n")
        if rep.get("pending"):
            w("### 待判定（冲突未解决）\n\n")
            for path, kind, why in rep["pending"]:
                w("- %s `%s` — %s\n" % (kind, path, why))
            w("\n")
    else:
        w("- 源 `%s`\n- 目标 `%s`\n\n" % (rep["source_url"], rep["target_url"]))
        w("## 合并记录\n\n")
        w("- 已记录合并 %d 条：`%s`\n" % (
            len(rep["merged_revs"]), " ".join(rep["merged_revs"][-12:]) or "无"))
        w("- 仍待合并 %d 个：`%s`\n\n" % (
            len(rep["eligible"]), " ".join(rep["eligible"]) or "无"))
        w("## 冲突\n\n- 内容冲突 %d\n- 树冲突 %d\n- 未版本化 %d\n\n" % (
            len(rep["conflicts"]), len(rep["tree_conflicts"]), len(rep["unversioned"])))
        if rep.get("blocked"):
            w("## 被跳过 / 被摘掉版本控制\n\n")
            for p in rep["blocked"]:
                w("- `%s`\n" % p)
            w("\n")
        if rep["content_diff"]:
            w("## 与源分支内容不同（需逐条理由）\n\n")
            for path, why in rep["content_diff"]:
                tag = "已声明" if path in rep.get("diff_explained", ()) else "**未声明**"
                w("- `%s` — %s（%s）\n" % (path, why, tag))
            w("\n")

    if rep["warnings"]:
        w("## 警告\n\n")
        for m in rep["warnings"]:
            w("- %s\n" % m)
        w("\n")
    w("## 结论\n\n")
    if rep["failures"]:
        w("**不通过**\n\n")
        for m in rep["failures"]:
            w("- %s\n" % m)
    else:
        w("**通过**\n")


# ---------------------------------------------------------------- 入口


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="审计一次分支合并：该合的都合了吗，合了的都没丢吗。只读。"
    )
    ap.add_argument("--source", required=True, help="源分支（被合入的一方）")
    ap.add_argument("--target", required=True, help="目标分支（接受合并的一方）")
    ap.add_argument("--repo", default=".", help="仓库路径，默认当前目录")
    ap.add_argument(
        "--vcs", default="auto", choices=("auto", "git", "svn"), help="默认自动判定"
    )
    ap.add_argument("--format", default="text", choices=("text", "md"))
    ap.add_argument("--out", help="写入文件；不指定则打印到标准输出")
    ap.add_argument(
        "--expect-diff",
        default="",
        help="已知且有意与源分支不同的文件，逗号分隔（含源分支有、工作副本里没有的）。"
        "svn 下用来区分「有意差异」与「丢了改动」；git 下 A 类断言不接受豁免。",
    )
    opts = ap.parse_args(argv)
    opts.expect_diff = {x.strip() for x in (opts.expect_diff or "").split(",") if x.strip()}

    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    try:
        root = os.path.abspath(opts.repo)
        if opts.vcs == "auto":
            vcs, detected_root, note = detect_vcs(root)
        else:
            vcs, note = opts.vcs, ""
            detected_root = root
        if vcs == "git":
            rep = build_report_git(opts, detected_root, note)
        else:
            rep = build_report_svn(opts, detected_root, note)
    except CannotJudge as e:
        sys.stderr.write("无法判定：%s\n" % e)
        return 2

    buf = []
    real_stdout = sys.stdout

    class Tee:
        def write(self, s):
            buf.append(s)

        def flush(self):
            pass

    sys.stdout = Tee()
    try:
        if opts.format == "md":
            print_md(rep, opts)
        else:
            print_text(rep, opts)
    finally:
        sys.stdout = real_stdout

    text = "".join(buf)
    if opts.out:
        with open(opts.out, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        sys.stdout.write("已写入 %s\n" % os.path.abspath(opts.out))
    else:
        sys.stdout.write(text)

    return 1 if rep["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())
