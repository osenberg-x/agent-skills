# 失效模式清单

评 R2 时按类过一遍。每条的重点不是「有没有这个问题」，而是「能不能写出触发它的具体交错或输入」。写不出来就跳过，不要写进报告。

一至四节是语言无关的形态，例子取自 C++/Qt；**第五节 Rust、第六节 Go 是同样四类在该语言下的具体清单**；第七节是方案评审。评审前先确认项目用什么语言，直接跳到对应小节，不要拿 C++ 的清单去套 Rust。

---

## 一、死锁

### 1. ABBA：加锁顺序反转

线程 A 持 L1 取 L2，线程 B 持 L2 取 L1。

触发条件长这样：「A 在 `handle_write()` 里持 `state_mutex_` 调 `publish()`，`publish()` 取 `queue_mutex_`；B 在 worker 里持 `queue_mutex_` 调 `on_publish_done()`，该回调取 `state_mutex_`」。

```cpp
// 线程 A
{ lock_guard a(state_mutex_); publish(); }      // publish() 内部 lock(queue_mutex_)
// 线程 B
{ lock_guard b(queue_mutex_); on_publish_done(); } // on_publish_done() 内部 lock(state_mutex_)
```

**评审动作**：把本次改动新增或删除的每一条「持锁 → 取锁」的边列出来，与既有全局顺序比对。一条反向边就是死锁，不需要真的观察到。

### 2. 持锁调用外部代码

持锁时调用虚函数、回调、`std::function`、插件、用户 handler，对方回头调本对象。

Qt 特别注意：同一线程里的 `connect` 默认是 `Qt::AutoConnection` → 同线程时按 **DirectConnection** 执行，`emit` 会在当前线程、当前栈上同步执行槽函数，锁还持着。槽里再调本对象的加锁方法 = 同线程二次加锁。

**评审动作**：持锁区间内出现的每一次 `emit`、回调、虚调用，问一句「这个槽会不会再进本对象」。

### 3. 持锁阻塞等待

持锁时 `join()` / `wait()` / `future.get()` / `queue.pop()` / 同步 IPC / 同步 DB 查询 / 网络请求。

两种后果：等待的对方需要这把锁 → 死锁；对方不需要 → 锁持有时间从微秒拉到毫秒，热路径上就是性能回归。

**评审动作**：找持锁区间里每一条可能阻塞的调用。

### 4. 同线程二次加锁

非递归 mutex，同一条调用链取两次。最常见来源是 public 方法各自加锁，然后一个调另一个。

```cpp
void set_state(State s) { lock_guard l(m_); state_ = s; notify(); }  // 持锁
void notify()          { lock_guard l(m_); ... }                     // 同线程再次进入 → 未定义行为
```

**评审动作**：对每个加锁的函数，列出它在持锁状态下调用的本类函数，检查这些函数是否也加锁。私有函数加锁、公开函数也加锁，是这类问题的固定温床。

### 5. 锁升级

`shared_mutex` 下两个线程各持 shared 锁，同时请求升级为 exclusive → 互相等对方释放。C++17 的 `shared_mutex` 不提供原子升级，只能「释放再取」，中间窗口的状态要能接受。

### 6. 析构与静态销毁顺序

全局/静态对象在另一个静态对象的析构里被使用；`Q_GLOBAL_STATIC` 在退出阶段被访问；`call_once` 内部递归进入同一个 `once_flag`。

**评审动作**：新增全局对象、单例、`atexit` 注册、静态局部变量时检查。

### 7. 条件变量

- `wait` 没包在 `while (!pred)` 里 → 虚假唤醒后继续跑。
- 谓词在锁外修改 → 等待方在「检查谓词」与「进入 wait」之间被抢占，唤醒丢失。
- 只用 `wait_for` 而不重查条件 → 超时被当作成功。
- 忘记 `notify` 的某条状态转移路径 → 单线程测试永远发现不了。

**评审动作**：`wait` 是否 `while (!pred)`；`pred` 的每一次修改是否都在同一把锁内；每条改变 `pred` 的路径后面有没有 `notify`。

### 8. 跨模块锁序不可见

你持锁调对方 API，对方内部加锁；对方回调你时你再加锁。两边各自的文档都正确，组合起来成环。

**评审动作**：跨 DLL / 跨进程的同步调用链要画出来，尤其「同步请求 + 回调返回」这种结构。

---

## 二、崩溃

### 1. 未检查的失败返回

错误路径上的指针、句柄、`optional`、`HRESULT`、`errno`、`QSqlQuery::exec()` 返回值没检查。正常路径都测过，错误路径没人跑过。

### 2. 悬垂与 UAF

- 返回局部变量的引用或指针。
- lambda `[&]` 捕获后投递到别的线程/队列 → 引用早已失效。
- `[this]` 捕获但没给 `QObject` context：Qt 只在**传了 context object** 时才在对象析构时断开连接；不传，槽会在对象死后被调用。
- 回调注册了没注销，对象先析构。
- 在构造函数里调用 `shared_from_this()`：此时还没有 `shared_ptr` 接管这个对象，内部的 `weak_ptr` 是空的。C++17 起抛 `bad_weak_ptr`，之前是未定义行为。

**评审动作**：每个异步边界（线程池投递、定时器、网络回调、信号槽、`deleteLater`）问：捕获了什么，谁保证它还活着，靠什么保证（不是靠注释）。

### 3. 线程亲和

- Qt：`QObject` 有线程亲和。跨线程直接调方法（而非队列连接）等于在错误线程执行。
- GUI 控件只在 GUI 线程更新。
- `QSqlDatabase` 连接不能跨线程使用；一个连接一个线程，跨线程共享连接是崩溃与静默错误的常见来源。
- COM STA 对象跨套间调用。

**评审动作**：新增的跨线程调用点，连接类型是队列还是直连，发信号的线程是哪个。

### 4. 容器与迭代器

- 遍历中插入/删除。
- `erase` 之后继续用迭代器或引用。
- `vector` 扩容后，之前取的 `&v[i]` 全部失效。
- `size() - 1` 用于空容器：`size_t` 下溢成极大值，循环跑飞。
- map/set 的 key 被绕过接口改掉（通过指针或 `const_cast`），破坏有序性。

### 5. 越界与整数

- 有符号与无符号比较。
- 长度计算：`len - offset`、`end - begin`、乘法溢出。
- `substr` / `memcpy` / `snprintf` 的边界与截断。
- 移位超过类型宽度；位域溢出。

### 6. 所有权

- double free；`delete` 栈对象；`new[]` 配 `delete`。
- 跨模块 new/delete：不同 CRT 或不同堆 → Windows 上直接崩。释放必须回到分配它的模块。
- `shared_ptr` 循环引用（泄漏）；`unique_ptr::release()` 后忘了接管（泄漏）；两个 `shared_ptr` 各自管理同一裸指针（double free）。

### 7. 异常边界

- 析构函数抛异常（C++11 起默认 `noexcept` → `std::terminate`）。
- 异常穿越 C 回调、驱动回调、线程入口、`extern "C"` 边界。
- `noexcept` 函数内部可能抛。
- `catch (...)` 吞掉异常后继续使用无效状态。

### 8. 初始化

- POD 成员未初始化。
- 静态初始化顺序（SIOF）：另一个 TU 的全局对象构造时用到你。
- 构造函数里调用虚函数（此时只有基类部分构造完成）。
- 初始化列表顺序与成员声明顺序不一致（编译器会警告，常被忽略）。

### 9. 关停

- detached 线程在对象析构后继续跑。
- 退出阶段静态对象已析构，仍有线程访问。
- `deleteLater` 投递后事件循环已停，对象永不析构，持有的资源不释放。
- 信号处理函数里做非 async-signal-safe 的事（分配、加锁、日志）。

### 10. 栈

- 递归深度与输入相关（目录遍历、JSON/XML 解析、正则）。
- 大对象放栈上（几十 KB 的缓冲区、`std::array`）。
- 变长数组与 `alloca` 在循环里。

---

## 三、资源与性能

- **异常与提前 return 上的泄漏**：RAII 是否覆盖所有出口；手工 `release()` 是否每条路径都配了释放。
- **无界增长**：消息队列、缓存（没有淘汰策略）、连接池、日志缓冲、事件历史、信号槽累积连接。
- **热路径代价**：锁、同步 IO、深拷贝、字符串拼接、临时对象、虚调用、日志格式化（参数在关闭日志时也算一次格式化）。
- **句柄耗尽**：fd、线程、GDI/HDC、定时器、DB 连接。
- **复杂度变化**：循环里查 map、循环里 `find` 容器、O(n²) 字符串拼接。

---

## 四、部分失败与状态一致性

- **半成品状态**：内存改了 DB 没改；DB 改了文件没改；A 表改了 B 表没改。三个存储里有两个成功就是数据损坏。
- **重试不幂等**：失败重试导致重复插入、重复扣减、重复发通知。
- **超时没真正取消**：接口超时返回了，后台任务还在跑并继续改状态。
- **错误被吞**：`catch` 后继续、返回值忽略、用默认构造的对象顶替。
- **没有事务边界的跨进程/跨库操作**：只能补偿，那么补偿逻辑在哪、谁触发、补偿失败怎么办。
- **部分成功被当成成功**：批量操作里有一条失败，整体返回值仍是成功。

---

## 五、Rust 检查点

Rust 把内存错误压到了编译期，代价是**错误变成了 panic 和挂起**。所以评审重点不是 UAF，是「哪里会 panic」「哪里会永远等」。

### 死锁与挂起

1. **锁顺序（ABBA）** —— 与 C++ 同理。`RwLock` 没有升级 API：持读锁想拿写锁只能先释放再取，中间有窗口；两个读者同时想升级，互相等。
2. **临时值活得比你以为的久** —— Rust 特有，也最容易漏：

    ```rust
    if let Some(v) = map.lock().unwrap().get(&k) {   // guard 是临时值
        drop_cache();                                // 这里再取同一把锁 → 死锁
    }
    ```

    `if let` 里的临时值活到整个 then 块结束（2024 edition 只把 else 分支的 drop 提前，then 块不变），`match` 的被匹配表达式同理。看到「在 `if let` / `match` 分支里再取同一把锁」，直接标。
3. **`Drop` 里加锁** —— 作用域结束时自定义 `Drop` 去取外层仍持有的锁。关闭、注销、清理路径上最常见。
4. **`MutexGuard` 跨 `.await`** —— `std::sync::MutexGuard` 不是 `Send`，跨 await 一般编译不过；`tokio::sync::Mutex` 可以，而且**不可重入**：同一任务里再取同一把锁就永远挂住。`parking_lot::Mutex` 同样不可重入。
5. **在 async 任务里做阻塞操作** —— `std::thread::sleep`、同步文件/网络 IO、长时间持 `std::sync::Mutex`、CPU 密集循环。占满 worker 线程后整个 runtime 停摆，现象和死锁一样，但线程都在跑。这是 tokio 项目最常见的「假死锁」，评审时优先怀疑它。
6. **`OnceLock` / `lazy_static` 初始化重入** —— 初始化闭包里访问同一个 static → 死锁，std 的 `Once` 不可重入。
7. **channel 互等** —— 有界 channel 满时发送方阻塞；接收方在同一任务里等发送方，互等。请求-响应共用一个 channel 时尤其容易。
8. **`join!` / `select!` 的语义** —— `join!` 等全部分支，某分支永不完成就是挂住。`select!` 会 drop 未选中的分支：取消安全（cancellation safety）不成立的 future 被 drop 会丢数据或留下不一致状态。这不是死锁，但同样是「请求永远没有结果」，归类时要分开。

### panic 与 UB

1. **`unwrap()` / `expect()` 在可达路径上** —— 区分两种：只有程序错误才可能触发的（可接受），外部输入就能触发的（缺陷）。后者集中在解析、类型转换、索引、poisoning 之后的二次 `lock().unwrap()`。
2. **索引与切片** —— `v[i]` 越界 panic；`&s[a..b]` 切在多字节字符中间 panic；按字节下标遍历含中文的字符串。
3. **整数溢出与 `as`** —— debug 下 panic，**release 下静默回绕**。评审时必须区分构建类型：这个减法下溢在 release 里会变成什么？`u64 as u32` 静默截断，`try_from` 才是检查过的。
4. **`RefCell` 重复借用** —— `borrow()` 未释放时再 `borrow_mut()` → panic。典型场景：借出后调回调，回调里又借。
5. **panic 跨 FFI** —— `extern "C"` 里 panic 过去是未定义行为，现在的版本直接 abort。导出给 C、驱动、其他语言的函数要么 `catch_unwind`，要么保证不 panic。
6. **`panic = "abort"` 的 release profile** —— `catch_unwind` 在 debug 里兜得住，release 直接杀进程。看 `Cargo.toml`，不要在 review 里假设 panic 可恢复。
7. **后台线程 panic 被吞** —— `thread::spawn` 的 panic 不传播，`JoinHandle` 返回 `Err`。调用方 `.ok()` 或直接忽略，功能就静默失效。评审动作：每个 `spawn` 的返回值去哪了。
8. **展开期间再 panic** —— `Drop` 里 panic 会 abort。
9. **`unsafe` 块** —— `transmute`、`get_unchecked`、`from_utf8_unchecked`、裸指针跨线程、手写 `Send`/`Sync`、`ManuallyDrop` / `mem::forget` 掉锁 guard。每个 `unsafe` 块都要能说出它依赖的不变量，说不出来的就是缺陷。
10. **栈溢出** —— 不保证尾调用优化，递归解析深输入 → SIGSEGV，不是 panic，`catch_unwind` 兜不住。

### 资源与调度

- `unbounded_channel` 没有背压 → 内存涨到 OOM。
- 按请求 `tokio::spawn` 而没有并发上限 → 任务堆积。
- `Arc` 循环引用、`Weak` 不检查升级结果 → 泄漏。
- 阻塞 IO 写在 async 上下文（见死锁第 5 条，同时也是性能问题）。

### 部分失败

- `?` 提前返回：多步操作做到一半，前面的副作用没有回滚。
- `let _ =` 显式吞掉 `Result`，`unwrap_or_default()` 把错误变成合法值。
- `Drop` 不能代替事务：DB + 文件 + 内存三个写操作之间没有原子性。

---

## 六、Go 检查点

Go 的崩溃几乎不来自内存错误，来自**并发原语用错**和**nil 的语义**。

### 死锁与挂起

1. **channel 互等** —— 无缓冲 channel 的发送没有接收方；有缓冲但满；接收方已退出，生产方永远阻塞。评审动作：每个发送点问「谁接收、接收方什么时候退出」；每个接收点问「谁发送、发送方会不会提前退出」。
2. **goroutine 泄漏** —— 阻塞在 send/recv 上的 goroutine 永不退出。`context` 没传下去、`time.Ticker` 没 `Stop`、HTTP body 没关，都是泄漏源。泄漏不崩，只是内存曲线一路向上，最后 OOM。
3. **`sync.RWMutex` 的写者优先** —— Go 的实现里，有写者在等锁时**新的读锁会被阻塞**。所以「持读锁 → 调另一个也取读锁的函数」，在有并发写者时会死锁。这条与 C++ `shared_mutex` 的行为不完全一样，别按 C++ 的直觉判。
4. **`Mutex` 不可重入** —— 同 goroutine 二次 `Lock` 直接死锁，没有「有时侥幸不崩」。
5. **`WaitGroup` 误用** —— `Add` 在 `Wait` 之后调用；`Done` 与 `Add` 数量不匹配；`WaitGroup` 被值传递复制；`Add` 写在 goroutine 内部，`Wait` 先返回。
6. **`sync.Once` 重入** —— `Do` 里的函数再调同一个 `Once.Do` → 死锁。
7. **`select` 的边界** —— 空 `select {}` 永久阻塞；channel 关闭后 `case <-ch` 永远就绪，配 `default` 变成 CPU 100% 的忙循环（关闭的 channel 读出零值且不阻塞，这个特性常被忘）。
8. **锁顺序（ABBA）** —— 与 C++ 同理，跨 goroutine 一样成立。
9. **`context` 没传下去** —— 上游取消了，下游还在等；表现为请求挂住，日志里看不到错误。

### 崩溃

1. **并发写 map** —— `fatal error: concurrent map writes` / `concurrent map read and map write`，**不可 recover**，直接杀进程。评审动作：每个 map 的访问是否在同一把锁下，或确实用了 `sync.Map`（它不是通用 map 的替代品，适合读多写少、key 集合稳定的场景）。
2. **nil 的语义每种都不一样** —— 写 nil map panic，读 nil map 返回零值；nil channel 的收发**永久阻塞**（看起来像死锁）；`close(nil)` panic；接口里的 typed nil 不等于 nil（`var p *T; var i I = p; i != nil` 成立）。
3. **关闭 channel** —— 重复 `close` panic；向已关闭 channel 发送 panic；有多个发送方时谁都不该关。规则：只在发送方关，且只有一个发送方。
4. **goroutine 里的 panic** —— 未 recover 的 panic 会**杀掉整个进程**，不像 Rust 只死一个线程。`recover` 只在同一个 goroutine 的 `defer` 里有效，包进工具函数返回的是 nil。
5. **循环变量捕获** —— Go 1.22 起 `for range` 的变量按迭代独立，但 `for i := 0; i < n; i++` 仍是共享变量；而且语义取决于 `go.mod` 里的 `go` 指令版本。评审动作：先看 go.mod 的版本行，再看闭包捕获的是哪个变量。
6. **slice 别名** —— `b := a[:2]` 与 `a` 共享底层数组；容量够时 `append` 原地写，两个切片互相覆盖。把切片交给 goroutine 同时 `append`，是数据竞争。
7. **接口断言** —— `x.(T)` 不带 `, ok` 会 panic；`switch x.(type)` 没有匹配的 case 时整个分支被静默跳过，新增一个类型实现同一接口后，这里不会报错也不会处理。
8. **`defer` 在循环里** —— 累积到函数返回才执行，文件句柄、锁、事务在循环里 `defer` 会耗尽资源。
9. **`os.Exit` 跳过 defer** —— 清理逻辑不执行，临时文件、锁、连接留在原地。
10. **数据竞争** —— `go test -race` 报出来的都是真的。看到共享可变状态没有同步，直接标，不要等测试跑出来。
11. **cgo / unsafe** —— Go 指针存进 C 内存违反规则；`unsafe.Pointer` 转换的生命周期；缺 `runtime.KeepAlive` 导致对象被提前回收。

### 资源与性能

- 每请求一个 goroutine，没有上限。
- `context.WithCancel` / `WithTimeout` 拿了 `cancel` 不调用：context 及其子节点不释放，泄漏到父 context 结束为止（`go vet` 的 lostcancel 会报）。
- 循环里的 `time.After`：每次新建定时器，Go 1.23 之前未触发的定时器不会被回收。
- 未 `Stop` 的 `Ticker`；未关闭的 `http.Response.Body`、`sql.Rows`、文件。
- 无界 `buffered channel`，等于没有背压。

### 部分失败

- `_ =` 忽略 error，或 `if err != nil { log.Print(err) }` 之后继续用无效结果。
- 部分写入、部分提交：批量操作里有一条失败，返回值仍是成功。
- `defer` 的清理顺序是后进先出；有依赖关系的资源（先开的先关）要显式排。

---

## 七、方案（非代码）的失效模式

- **跳步**：「然后接入引擎」——接哪个接口、谁调用、失败返回什么、谁负责重试。
- **未定义的数据结构**：字段、类型、生命周期、所有权、变量可空性。
- **职责重叠**：同一件事两个模块各做一半，或者两边都以为对方会做。
- **隐式假设**：「这里一定是单线程」「配置一定存在」「客户端一定是最新版」「时钟一定单调」。
- **不可逆步骤**：删数据、改协议、换存储引擎，没有回退路径。
- **依赖不存在**：假设的 API、端点、字段、枚举值在当前版本里没有——回源码核对。
- **迁移失败**：迁移到一半失败怎么办；迁移后旧版本还能不能跑。
- **验收不可判定**：「性能可接受」「交互流畅」「尽量不影响现有功能」——这些不是验收条件。

---

## 怎么确认，而不是猜

- 能编译就编译，能跑测试就跑测试。并发与内存问题优先上动态检测工具，性价比最高。
- 全仓 `grep` 找调用点，不要靠记忆和「我记得只有这一处」。
- 画锁序图、线程表，比在脑子里推演可靠。
- 跑不了的，在报告里写「未验证」，不要把推理写成结论。

按语言选工具：

| 语言 | 命令 | 能抓到什么 |
|---|---|---|
| C++ | `-fsanitize=address`（ASan，GCC/Clang）、`/fsanitize=address`（MSVC）、Application Verifier 的 PageHeap / Handles | UAF、越界、泄漏、句柄误用 |
| C++ | `-fsanitize=thread`（TSan）——**只有 Linux/macOS 构建能跑，Windows 没有后端** | 数据竞争 |
| Rust | `cargo test`、`cargo clippy -- -D warnings` | 常见误用；clippy 的 `await_holding_lock` 直接抓 guard 跨 await |
| Rust | `cargo build --release` 后再读一遍整数与 `debug_assert` | release 下才出现的回绕与失效断言 |
| Rust | `cargo miri test`、`--features loom` | unsafe 的 UB、并发交错的穷举 |
| Go | `go vet`、`go test -race` | 锁复制、printf 参数、真实的数据竞争 |
| Go | `go build -gcflags=all=-d=checkptr=2` | unsafe 指针运算违规 |

工具跑不出来不等于没问题，跑出来的一定要修。报告里写清跑了哪些、哪些没跑。
