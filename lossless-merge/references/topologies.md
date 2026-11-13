# 分支拓扑：方向、回流、重复合并

合并出错最多的地方不是冲突，是**方向**和**合过没有**。这两件事都在合并之前就能查清。

---

## 一、先判定方向

「把 A 合进 B」和「把 B 合进 A」是两次完全不同的操作，结论不能互换。判定靠祖先关系，不靠分支名。

```bash
git merge-base --is-ancestor <A> <B>      # 退出码 0 = A 是 B 的祖先，A 上的东西 B 都有了
git merge-base <A> <B>                     # 分叉点
git log --oneline --graph --all --decorate -20
```

| 判定结果 | 含义 | 该做什么 |
|---|---|---|
| A 是 B 的祖先 | B 已包含 A 的全部历史 | 合 A→B 是空操作（除非 A 有新提交）。要合并就去合 B 的新提交 |
| B 是 A 的祖先 | 典型 feature 从主干切出 | 正常的三方合并 A→B |
| 互为分叉（有 common ancestor，各自前进） | 常规情形 | 三方合并，分叉点即基准 |
| 没有共同祖先 | 历史不相干 | 停。`--allow-unrelated-histories` 会造出一个无法追溯的合并 |

svn 没有祖先查询，用 mergeinfo：

```bash
svn mergeinfo --show-revs eligible ^/branches/<source>    # 还没合过来的
svn mergeinfo --show-revs merged   ^/branches/<source>    # 已经合过的
svn log -q --stop-on-copy ^/branches/<source>             # 分支创建点与它自己的提交
```

两条 `mergeinfo` 都要在**目标**的工作副本里执行。

---

## 二、四种方向，四种规则

### 1. 前进合并：feature → trunk / develop / main

最常见的一次性合并。本 skill 的主流程就是它。

要点：合并后这条分支**是否继续存活**必须现在决定。

- **结束**（功能已进主干，分支不再改）→ 只冻结：停止在上面提交，等团队按自己的规矩处理。**本 skill 不删分支，也不建分支**——生命周期管理是用户的决定，agent 连命令都不代跑（见主文件「绝对禁止的动作」）。
- **继续开发**（还要在这个分支上迭代）→ 必须处理「已合并」的记录，否则下次合并会重复或冲突。git 靠 `--no-ff` 的合并提交天然记录；svn 需要 `--record-only`，见第五节。

### 2. 同步合并（回灌）：trunk → feature

长期分支（feature、release）定期把主干合进来，避免最后一次性解决三个月的分叉。

要点：

- **这不是「合并」，是「同步」。** 它的冲突量往往比最终合并更大，因为主干上别人的改动一直在进。
- 同步之后，feature 分支历史上的改动被 rebase 过或被别人的提交混在一起了——**不要对已同步过的分支再 rebase**。
- 审计判据不变：合进来的主干改动一个都不能少。方向反了就是「把 feature 的未完成功能灌进主干」，那是最坏的一种事故。

### 3. 回流：release / hotfix → trunk → develop

热修在 release 分支上做，然后要回到主干，再回到开发线。

**规则：沿层级逐级往上，不跳级。**

```
hotfix/x ──→ release/2.3 ──→ trunk ──→ develop
```

| 做法 | 后果 |
|---|---|
| 逐级往上（正确） | 每一级都有 mergeinfo 记录，下一级只合它没见过的 |
| 跳过中间层，hotfix 直接合 develop 和 trunk 各一次 | 两边分别记录了同一批 revision，日后 release→develop 会把它们当「已合」跳过，而实际内容可能因冲突解决不同而不一致 |
| 同时从两个源合同一批改动到同一个目标 | mergeinfo 出现两条来源记录，后续 eligible 计算失去意义 |

git 侧的对应规则不同：git 没有 mergeinfo，靠祖先关系判断。同一批改动被 merge 两次（比如 hotfix 分别合进 main 和 develop），**git 会认为是两条独立的历史线**，不会报错，但会产生两个内容相近的合并提交，日后 revert 一个、留下另一个，就成了「一半修好一半没修」。回流链在 git 下更推荐：hotfix → main 合并，然后 main → develop 合并（让 develop 通过 main 拿到，而不是再从 hotfix 合一次）。

### 4. 双向：既前进又回灌

一个分支既往里合、又往外合，是最容易把记录搞乱的情形。做之前先回答：**这条分支的历史和主干是不是已经互相纠缠到无法判定基线**。如果已经纠缠，先停下来算清 mergeinfo / 祖先关系，不要靠试。

---

## 三、判断「合过没有」

四种信号，含义不同，**互相矛盾时以内容为准**。

| 信号 | 命令 | 它回答的问题 |
|---|---|---|
| 祖先关系 | `git merge-base --is-ancestor` / `git branch --merged <target>` | 这个分支的头部是否已在目标的历史里 |
| 补丁等价 | `git cherry -v <target> <source>` | 每个提交是否有一个**一对一**的等价补丁已在目标（`-`） |
| svn 记录 | `svn mergeinfo --show-revs eligible` | 按 mergeinfo，还有哪些 revision 没合 |
| 内容比对 | `git diff <target> <source>` / A 类断言 | 目标当前的内容是否真的缺源分支的东西 |

**`cherry` 只在「一个提交对一个提交」时有效。** 三个提交被 squash 成一个，`cherry` 会把三个全标 `+`（已实测：squash 后 `-` 一个都没有，而 `git diff main feature` 是空的）。别拿它判断 squash。

**信号不一致时的典型情形**：

- `branch --merged` 说没合过，`git diff <target> <source>` 却是空的 → 曾经 squash 过（或逐个 cherry-pick 过）。这是最危险的一种：内容进去了，记录没有。**判据是内容比对，不是 `cherry`。**
- `branch --merged` 说合过，内容比对却发现缺东西 → 合并之后有人 revert 过，或者冲突解决时丢了。
- mergeinfo 说都合过了，`svn diff` 却还有差异 → mergeinfo 被手工改过，或用 `svn diff | patch` 代替了 `svn merge`。

**只要出现不一致，就不能凭任何一个信号继续。** 用内容比对定下来，并把不一致本身写进报告。

---

## 四、squash 与 rebase 的后果

两者都会**改变提交的身份**（新的 commit id，不同的父），而对分支合并来说，「身份」就是记录本身。

```
feature:  A ─ B ─ C
main:     A ──────── S(squash of B+C)
```

squash 之后：

| 想做的事 | 结果 |
|---|---|
| `git branch --merged main` | **不包含 feature**（C 不是 main 的祖先） |
| `git cherry -v main feature` | 三个提交**全标 `+`**（S 的补丁不等于 B 或 C 中任何一个）——这条命令看不出「已经 squash 过」 |
| `git diff main feature` | **空**。这才是判据：内容一致，历史不认 |
| 再 `git merge feature` | 干净合并，一个文件都不改，只多出一个冗余合并提交。只有在 S 与 B+C 的内容不一致时（squash 时手工解过冲突、后来又打过补丁），才在差异处冲突 |
| `git revert` 想撤销这个功能 | 撤销 S 一处；feature 上的 B、C 在 git 眼里仍然「没合过」，**再合一次功能就复活**（已实测） |

真正贵的不是「再合一次」，是「撤销后再合一次」。前者只是历史脏，后者是修过的 bug 自己走回来了。

rebase 同理，而且更隐蔽：rebase 后提交 id 变了，任何「按 commit id 记录过合并」的东西全部失效；如果这个分支已经 push 过，别人的历史就与它对不上了。

**结论：分支合并不用 squash、不用 rebase。** 需要线性历史是另一个问题，用 squash merge 解决它，代价是永久失去「这条分支合过」这个事实。如果团队规范强制 squash，那么源分支必须当场废弃，并在报告里写死这一条——这是允许 squash 的唯一条件。

---

## 五、svn 的合并记录

### mergeinfo 是什么

属性 `svn:mergeinfo`，形如：

```
/branches/offline-queue:1234-1290
/trunk:1200-1215
```

意思是「这些 revision 已经从这些来源合进当前节点」。它**是下一次合并计算的输入**，不是日志。改坏它，下次合并的结果就错。

### 重新整合只能一次（1.7 及以前）

`svn merge --reintegrate ^/branches/x` 把分支合回主干后，这条分支的 mergeinfo 里就没有「主干还缺什么」的概念了。**再次 reintegrate 会报错**。

处理：

```bash
# 在分支的工作副本里，把主干那次合并提交标记为「已记录、不必再合」
svn merge --record-only -c <trunk的合并提交revision> ^/trunk
svn commit -m "Block r<rev>: already merged into trunk"
```

**svn 1.8 起不再需要 `--reintegrate`**，客户端自动判定重新整合，上述限制也一并消失。但 `--record-only` 仍然是阻断重复合并、补齐记录的正当手段。先确认版本：`svn --version --quiet`。

### 不许跨层级合并

svn 的黄金规则：**只在父子之间合并**。

```
trunk ──┬── branches/release
        ├── branches/feature-a
        └── branches/feature-b
```

- 允许：`feature-a ↔ trunk`、`release ↔ trunk`
- 禁止：`feature-a ↔ feature-b`、`release ↔ feature-a`

兄弟分支之间合并会让 mergeinfo 变成网状，之后无法判断「谁还缺谁的东西」，`eligible` 的语义失效。确实需要两个功能分支互相取改动时，走主干中转，或者用 `svn merge -c` 挑单个 revision 并在提交信息里写明。

### 用 patch 代替 merge

```bash
svn diff -r 1234:1290 ^/branches/x > x.patch
svn patch x.patch
```

代码进去了，mergeinfo 没变。下次 `svn merge ^/branches/x` 会把同样的改动再合一遍。**看到「合并后代码正确，但下次合出现大量重复冲突」，先查有没有人这么干过。**

---

## 六、revert 一个合并之后

### git

```bash
git revert -m 1 <merge-sha>       # -m 1 = 保留第一个父（即合并时的目标分支）那一侧
```

被 revert 掉的改动在历史里仍然算「已合并」。再合一次源分支时，**这些改动不会回来**——git 认为它们已经在历史里了。要恢复必须：

```bash
git revert <revert-sha>           # 把撤销再撤销
```

这个坑的代价很高：半年后有人合同一个分支，发现「明明合了却没有这个功能」，查半天。**报告里必须写明这次 revert 以及后续要合源分支时的正确做法。**

### svn

```bash
svn merge -c -<rev> .             # 反向合并该 revision
```

反向合并会写 mergeinfo，记录是完整的。但同理：被反向合并的 revision 之后不会再合进来，要恢复得再反向一次。

---

## 七、多仓库与外部依赖

### git submodule

父仓库记录的是子模块的**一个提交指针**，合并父仓库时冲突的是指针本身。

顺序必须是：

1. 先在子模块里走一遍本流程（它自己也是一次分支合并）。
2. 子模块指向合并后的提交。
3. 再合并父仓库的指针。

反过来做（先合父仓库指针，再合子模块）会导致父仓库指向一个子模块历史上不存在的状态。两边都推进过指针时，父仓库的冲突表现为 add/add——**选一个 commit 不等于合并完成**，子模块内部的合并仍然要做。

### svn:externals

外部依赖是属性，不是内容。合并 externals 等于合并属性：URL 与 revision 指向谁，以谁为准。合并后必须确认：

```bash
svn propget svn:externals -R .
```

改过的 external 等于换了第三方库版本，要单独确认它和本次合并的代码能不能一起构建。

---

## 八、拓扑对照表

| 情形 | 方向判定 | 特别要做的 | 特别不能做的 |
|---|---|---|---|
| feature → trunk | `merge-base --is-ancestor` 确认未合 | 决定分支存废；`--no-ff` 留记录 | squash |
| trunk → feature（同步） | 主干是对方的祖先时才是同步 | 同步后不再 rebase 该分支 | 把同步结果当成功能提交合回主干 |
| release → trunk | mergeinfo eligible / 祖先关系 | 逐级往上；git 侧从 main 中转到 develop | 跳级；两个源合同一批改动 |
| hotfix → release → trunk → develop | 先确认 hotfix 已进 release | 保持层级；每级的 mergeinfo 连续 | 从 hotfix 直接合多个目标 |
| 已合过一次再合 | `cherry` + 内容比对 | 差异逐项给出理由 | 凭 `--merged` 判断「已合过所以不用管」 |
| squash 过的分支再合 | `cherry` 显示 `-`，`--merged` 显示未合 | 视为首次合并，但要重解 S 覆盖的全部改动 | 直接 merge 期待 git 自动跳过 |
| revert 过合并的分支再合 | 历史里有 revert 记录 | 先 revert 那个 revert | 以为重新合一次就回来了 |
| 无共同祖先 | 无 merge base | 停，确认是否真的同一个仓库 | `--allow-unrelated-histories` |
