# 取评审材料：git / svn / 无版本控制

评审的第一步是**把范围写成一条可以重放的命令**。写不出来的范围，事后没人能确认你到底评了什么。

报告里不要写「最近这些改动」，写 `git diff main...HEAD` 或 `svn diff -c 12345`。

---

## git

### 取改动

```bash
git diff main...HEAD                 # 分支相对分叉点的全部改动
git diff HEAD~3..HEAD                # 最近三个提交
git diff HEAD                        # 暂存区 + 工作区的全部未提交改动
git diff --cached                    # 只看已 git add 的
git status --porcelain               # 未提交 + 未跟踪
git diff -M --stat                   # 检测重命名后的改动面
```

**`git diff` 只看未暂存的改动。** 评审一个「已经 `git add -A` 但还没提交」的改动时，`git diff` 是空的，要用 `git diff HEAD`。也不要用 `--no-index /dev/null` 去拼未跟踪文件的 diff——它的退出码在有差异时是 1，会被脚本当成命令失败。

**未跟踪文件必须手动补进范围。** `git diff` 只覆盖已跟踪文件，新加的 `.cpp` / 配置文件里的缺陷在 diff 里根本不出现。`git status` 里前缀 `??` 的就是。

### 查历史

```bash
git log --oneline -10 -- path/to/file   # 这个文件最近的改动
git log -S'func_name' --oneline         # 某个符号是哪个提交引入/删掉的
git blame -L 120,180 path/to/file       # 逐行归属，找改动前的上下文
```

`git log` 里出现「fix」「revert」「hotfix」的文件，再动它的风险高于平均。

### 临时回退验证测试

```bash
git stash -u      # 连未跟踪文件一起收走
# 跑测试，看是否失败
git stash pop
```

---

## svn

### 先看清工作副本的状态

```bash
svn status                  # 本地改动全貌
svn status -v               # 带 revision，检查工作副本是否混合版本
svn status --no-ignore      # 被 ignore 的也列出来
```

状态码的含义，评审时按这个读：

| 码 | 含义 | 评审时怎么处理 |
|---|---|---|
| `M` | 内容修改 | 正常纳入 |
| `A` | 计划新增 | 纳入，但要确认文件真的存在且被 `svn add` 过 |
| `D` | 计划删除 | **删除行同样要评**，见主文件纪律第 2 条 |
| `R` | 替换 | 当成「删一个 + 加一个」看，很容易漏掉属性与权限的变化 |
| `?` | 未版本化 | **必须手动纳入范围**，`svn diff` 看不见它 |
| `!` | 文件丢失但未 `svn delete` | 通常是误删或移动没记录，先问清楚 |
| `C` | 冲突未解决 | 冲突没解决不能评审，先解决再取 diff |
| `~` | 被其他类型的同名对象阻塞 | 版本库里有问题，先修工作副本 |
| `I` | 被 ignore | 新增的构建产物或本地配置，确认不是漏提交的源文件 |
| `L` | 被锁定 | 有人正在改同一个文件，知会一声 |
| `S` | switched，相对父目录指向了别的库位置 | **这条最坏**：`svn diff` 比的是另一个分支，你以为的基线不存在。先用 `svn info` 看 URL |
| `X` | 由 `svn:externals` 产生的未版本化目录 | 外部依赖，版本由 externals 决定，内容不在本目录的 diff 范围里 |

**混合版本工作副本**：`svn status -v` 里各文件的 revision 不一致时，diff 的上下文来自不同基线，评出来的结论不可靠。先 `svn update`，或在报告里写明基于哪个 revision。

### 取改动

```bash
svn diff                          # 工作副本 vs BASE
svn diff --summarize              # 只列改动文件与动作，先看面积
svn diff -c 12345                 # 该次提交带来的改动
svn diff -r 12300:12345           # 一段区间
svn diff path/to/dir              # 限定范围
svn diff --diff-cmd bc3           # 换外部 diff 工具
svn cat -r 12344 path/to/file     # 取旧版本内容，看改动前的完整上下文
```

`svn diff -c REV` 里 `-c` 是「这一个 revision 带来的变化」，`-r A:B` 是「两个状态之间的差异」。评审一个已提交的改动用前者，评审一次合并或一段开发期用后者。

评已提交的改动时，用 URL 形式可以不看本地工作副本的状态，避免本地修改混进来：

```bash
svn diff -c 12345 ^/trunk/src
```

### 未版本化文件

```bash
svn status | grep '^?'      # 列出来
```

`?` 的文件 `svn diff` 完全不显示。评审范围里如果包含新文件，要么先把文件内容直接读一遍，要么在报告里明确写「该文件按新增整体评审」。**这一条是 svn 下最容易漏的地方**：git 至少 `git status` 会提醒你，svn 的新文件在 diff 里彻底隐形。

### 属性改动：svn 独有的评审点

`svn diff` 会在文件末尾输出 `Property changes on:` 段落。这一段经常被跳过，但它能改变构建结果：

| 属性 | 改了什么 |
|---|---|
| `svn:externals` | 引入或切换了外部依赖的版本 —— 等于换了第三方库，必须单独评 |
| `svn:mime-type` | 被标成二进制后，**以后所有 diff 都是 "Cannot display"**，改动从此不可见 |
| `svn:eol-style` | 行尾策略，改错会导致整文件 diff、编译告警、脚本执行失败（CRLF 的 shell 脚本） |
| `svn:ignore` | 忽略规则变化，可能让本该提交的文件消失 |
| `svn:mergeinfo` | 合并记录，被误改会导致后续合并重复或漏合 |
| `svn:needs-lock` | 协作策略变化 |

```bash
svn propget svn:externals -R .
svn diff --depth=empty .          # 只看目录属性
```

### 二进制文件

diff 里出现 `Cannot display: file marked as a binary type` 或 `(binary)` 时，这个文件的改动**在评审材料里是空白的**。要么单独比对两个 revision，要么在报告里明确写「该文件未评审」。

```bash
svn cat -r 12344 a.dll > /tmp/a.old
svn cat -r 12345 a.dll > /tmp/a.new
cmp /tmp/a.old /tmp/a.new
```

### 查历史

```bash
svn log -l 10 path/to/file        # 这个文件最近十次提交
svn log -v -l 20                  # 带改动文件列表
svn blame path/to/file            # 逐行归属
svn log -r 12345 --diff           # 某次提交改了什么
```

### 分支与合并

合并的评审要回答两个问题：该合的合了吗，合重了吗。

```bash
svn mergeinfo --show-revs eligible ^/branches/feature-x   # 还没合过来的
svn mergeinfo --show-revs merged   ^/branches/feature-x   # 已经合过的
svn log -q --stop-on-copy -r 1:HEAD ^/branches/feature-x  # 这个分支自己的提交
```

前两条要在**合并的目标**工作副本里跑，`^/branches/feature-x` 是被合并的来源。

`svn:mergeinfo` 被手工改过、或有人用 `svn diff | patch` 代替 `svn merge` 时，合并记录和实际代码会不一致。评审合并时，代码正确不代表记录正确。

### 临时回退验证测试（svn 下先备份）

`svn revert` 不可撤销，直接跑会把改动删掉。

```bash
svn diff > /tmp/review-backup.patch    # 1. 备份，注意未版本化文件不在 patch 里
cp -r src /tmp/src.bak                 # 2. 怕丢就整目录再备一份
svn revert path/to/file                # 3. 回退
# 跑测试，看是否失败
svn patch /tmp/review-backup.patch     # 4. 还原
svn status                             # 5. 确认还原干净
```

用 `svn patch` 还原时可能因为上下文变化失败，所以第 2 步的整目录备份不要省。

---

## 没有版本控制

有些目录根本没有 VCS，或者对方只给了两个文件夹。

```bash
diff -ruN old/ new/ | head -200       # 递归 diff，先看前 200 行判断规模
diff -rq old/ new/                    # 只列哪些文件不同
diff -ruN --exclude='*.o' --exclude=build old/ new/
```

**`-N` 不能省。** 没有它，只在 `new/` 里存在的文件只输出一行 `Only in new/: x.cpp`，内容根本不进评审材料；删掉的文件同理。新文件要按整文件评，不是按 diff 评。

- **忽略无关差异**：构建产物、日志、`.o`、`node_modules`，否则 diff 会被噪音淹没。
- **二进制文件**：`sha256sum` 或 `certutil -hashfile <file> SHA256` 比对，不同就单独看。
- **按时间找改动**：`find . -newer baseline.txt -type f`，先确认清单再逐个看。
- **只在报告里声明基线**：没有 VCS 就没有可复现的 revision，报告里必须写清「基于 A 目录与 B 目录的对比，时间戳 X」，否则结论无法复验。

---

## 三种情况的共同要求

1. **范围可重放**：一条命令或一对目录路径，别人照着能取出同一份材料。
2. **未纳入版本控制的文件不能漏**：git 的 `??`、svn 的 `?`、无 VCS 时的新目录。
3. **二进制与被跳过的文件要显式声明**：在报告里写「未评审」，不要沉默略过。
4. **基线要固定**：git 的 base commit、svn 的 revision、无 VCS 的时间戳。基线漂移时，R3 的兼容性结论全部作废。
