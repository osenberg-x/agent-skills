#!/usr/bin/env python3
"""对比阶段文档里的代码块与项目里的实际实现。

用法:
    python scripts/compare_stage.py --doc docs/superpowers/tutorials/x/01-login.md --root .

约定:
    代码块的前一行给出目标文件      <!-- file: src/auth/login.py -->
    只改局部时再加一行范围标记      <!-- region: def login(username, password) -->

退出码:
    0 全部一致，且没有需人工处理的块
    1 有差异或文件缺失
    2 文档里没有可对比的代码块
    3 有片段块或未标注块，需人工比对
"""

import argparse
import difflib
import pathlib
import re
import sys

FENCE_RE = re.compile(r"^(`{3,}|~{3,})\s*(\S*)\s*$")
FILE_RE = re.compile(r"^<!--\s*file:\s*(.+?)\s*-->$")
REGION_RE = re.compile(r"^<!--\s*region:\s*(.+?)\s*-->$")
HEADING_RE = re.compile(r"^##\s+(?:\d+[.、]\s*)?(.+?)\s*$")


def read_lines(path):
    """读文本，返回 (行列表, 读法)。UTF-8 优先，其次 GBK，最后替换解码。"""
    data = path.read_bytes()
    for enc, label in (("utf-8-sig", "utf-8"), ("gbk", "gbk")):
        try:
            return data.decode(enc).splitlines(), label
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace").splitlines(), "utf-8(replace)"


def find_blocks(lines):
    """切出带 file 标记的块，并统计「实现」一节里没标记的块。

    返回 (blocks, unmarked)。unmarked 只统计「实现」标题到下一个二级标题之间
    的围栏块——其他节的命令块、输出块本来就不该有 file 标记。
    """
    blocks, unmarked = [], []
    in_impl = False
    pending_file = pending_region = None
    i, n = 0, len(lines)
    while i < n:
        stripped = lines[i].strip()

        heading = HEADING_RE.match(stripped)
        if heading:
            in_impl = heading.group(1).startswith("实现")
            pending_file = pending_region = None
            i += 1
            continue

        marker = FILE_RE.match(stripped)
        if marker:
            pending_file, pending_region = marker.group(1), None
            i += 1
            continue
        marker = REGION_RE.match(stripped)
        if marker and pending_file:
            pending_region = marker.group(1)
            i += 1
            continue

        fence = FENCE_RE.match(stripped)
        if not fence:
            # 标记只对紧邻的代码块生效（中间可以隔空行），隔了正文就作废
            if stripped:
                pending_file = pending_region = None
            i += 1
            continue

        fence_text, lang = fence.group(1), fence.group(2)
        closer = re.compile(
            r"^" + re.escape(fence_text[0]) + "{" + str(len(fence_text)) + r",}\s*$"
        )
        body = []
        j = i + 1
        while j < n and not closer.match(lines[j].strip()):
            body.append(lines[j])
            j += 1

        if pending_file:
            blocks.append({
                "file": pending_file,
                "region": pending_region,
                "lang": lang,
                "body": body,
                "line": i + 1,
            })
        elif in_impl:
            unmarked.append({"lang": lang or "-", "line": i + 1})

        pending_file = pending_region = None
        i = j + 1
    return blocks, unmarked


def normalize(lines):
    """统一 Tab 宽度、去掉行尾空白与空行；缩进层级不同仍算差异。"""
    out = []
    for line in lines:
        line = line.expandtabs(4).rstrip()
        if line:
            out.append(line)
    return out


def diff_lines(doc_body, user_body):
    doc_lines, user_lines = normalize(doc_body), normalize(user_body)
    if doc_lines == user_lines:
        return None
    return list(difflib.unified_diff(
        doc_lines, user_lines,
        fromfile="文档", tofile="用户实现", lineterm="", n=3,
    ))


def main():
    parser = argparse.ArgumentParser(description="阶段文档与实现的差异对比")
    parser.add_argument("--doc", required=True, help="阶段文档路径")
    parser.add_argument("--root", default=".", help="项目根目录，默认当前目录")
    parser.add_argument("--quiet", action="store_true", help="只输出问题项与汇总")
    args = parser.parse_args()

    doc_path = pathlib.Path(args.doc)
    if not doc_path.is_file():
        print(f"找不到文档: {doc_path}", file=sys.stderr)
        return 2

    lines, doc_enc = read_lines(doc_path)
    if doc_enc != "utf-8":
        print(f"[ENCODING] 文档不是 UTF-8，按 {doc_enc} 读取", file=sys.stderr)

    blocks, unmarked = find_blocks(lines)
    if not blocks:
        print("文档里没有找到带 <!-- file: --> 标记的代码块。", file=sys.stderr)
        for block in unmarked:
            print(f"[UNMARKED] 第 {block['line']} 行 ({block['lang']}): 缺 <!-- file: --> 标记",
                  file=sys.stderr)
        return 2

    root = pathlib.Path(args.root).resolve()
    matched = mismatch = missing = manual = 0
    warned = set()

    def warn_encoding(label, enc):
        if enc == "utf-8" or label in warned:
            return
        warned.add(label)
        print(f"[ENCODING] {label}: 不是 UTF-8，按 {enc} 读取", file=sys.stderr)

    for block in blocks:
        label = block["file"]
        if block["region"]:
            label += f"  (region: {block['region']})"
            manual += 1
            print(f"[MANUAL]  {label}  第 {block['line']} 行: 片段模式，需人工比对")
            continue

        target = (root / block["file"]).resolve()
        if not target.is_file():
            missing += 1
            print(f"[MISSING] {label}  第 {block['line']} 行: 文件不存在")
            continue

        user_body, user_enc = read_lines(target)
        warn_encoding(block["file"], user_enc)
        diff = diff_lines(block["body"], user_body)
        if diff is None:
            matched += 1
            if not args.quiet:
                print(f"[MATCH]   {label}")
        else:
            mismatch += 1
            print(f"[DIFF]    {label}  第 {block['line']} 行")
            for line in diff:
                print(f"    {line}")

    for block in unmarked:
        print(f"[UNMARKED] 第 {block['line']} 行 ({block['lang']}): "
              f"「实现」一节里的代码块没有 <!-- file: --> 标记")

    if mismatch or missing:
        code = 1
    elif manual or unmarked:
        code = 3
    else:
        code = 0

    print()
    print(f"汇总: {matched} 一致, {mismatch} 有差异, {missing} 缺失, "
          f"{manual} 片段需人工, {len(unmarked)} 未标注")
    if code == 3:
        print("退出码 3：先把需人工的块比对完，结论写进 PROGRESS，再判通过。")
    return code


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    sys.exit(main())
