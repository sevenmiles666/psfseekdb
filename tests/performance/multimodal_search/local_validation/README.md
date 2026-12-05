# SeekDB 决赛自测复核

实验在本机 6 vCPU 的 Linux ARM64 虚拟机运行。原版入口、数据清单和质量门槛取自参赛仓库的 [自测说明](../STUDENT_GUIDE.md)。参赛基线为 `e94e71bb1a2076befb29d7aef0f51d701966a5bc`。本轮为本地自测。

| Unit | 核对结果 | 证据 |
|---|---|---|
| A1 数据导入与向量生成 | CSV、嵌套 JSONL、Parquet 的字段与记录对照通过。文本、图片、缺失输入及异步图片生成通过。 | [基线功能回归](baseline-mysqltest.txt) |
| A2 检索路线 | 文搜图返回 `30,20,10`，图搜图返回 `10,20,30`，图文联合返回 `20,10,30`。三组均与手算一致。 | [结果](routes/events.jsonl) · [SQL 与计划](routes/sql.jsonl) |
| A3 过滤与融合排序 | 无过滤的最近两行是其他租户的 98 和无权限的 99，授权后都未占候选。全文是 `10,20`，向量是 `30,20`，RRF 让两路均为第二的 20 排第一。等权下 `2/62 > 1/61`。同时验证实际全文索引和 ANN 计划。 | [结果](routes/events.jsonl) · [SQL 与计划](routes/sql.jsonl) |
| B1 事务快照与索引可见性 | 双会话交错更新和回滚。写会话能看到未提交的新源行，读会话继续看到旧源行和向量。有效更新提交并回写后，旧快照仍通过 ANN 找到旧版，结束快照后找到新版。 | [SQL](v1/sql.jsonl) |
| B2 乱序回写与对象身份 | 先扣住旧 Mock 请求，等新向量写回并可搜再放行旧请求。普通更新及删行后复用相同主键和业务版本均通过。最终源行、向量和 ANN 均对应新记录。 | [时序](v1/events.jsonl) · [SQL](v1/sql.jsonl) |
| B3 故障恢复与重试 | 任务已领取、Mock 响应被扣住时强制终止 seekdb。重启后任务 ID、租约和未写回状态均保留。约 300 秒后执行第二次请求，任务清空，正确向量可由 ANN 检索。 | [基线](v1/events.jsonl) · [候选](candidate/events.jsonl) |
| C1 静态查询性能 | 基线和候选均通过质量和性能门槛。QPS 和 P99 见下表。 | [原版基线](c2-baseline/benchmark/summary.json) · [原版候选](c2-candidate/benchmark/summary.json) |
| C2 持续更新检索 | 两场景复用同一套原版查询。基线与候选都提交 20/20 次更新，各检查点最差桶 Recall 与 nDCG 均为 1.000。 | [基线更新明细](c2-baseline/benchmark/update-1/summary.json) · [候选更新明细](c2-candidate/benchmark/update-1/summary.json) |
| C3 更新到可搜索延迟 | 用事务提交、worker 领取、Mock 收发、点查向量及 ANN 首次命中分段。64 行突发时主要耗时在提交到任务领取。 | [分段统计](c3-comparison.json) · [候选补丁](ai-worker-cooldown.patch) |

## 原版端到端对照

| 版本 | 静态 QPS / P99 | 持续更新 QPS / P99 | 更新就绪 P99 | 查询错误率 | QPS 总和 |
|---|---:|---:|---:|---:|---:|
| 基线 | 44.05 / 1,812 ms | 43.35 / 1,565 ms | 965 ms | 0% | 87.40 |
| 移除成功后的 10 ms 固定休眠 | 33.70 / 1,985 ms | 31.85 / 2,104 ms | 1,484 ms | 0% | 65.55 |

两次原版性能测试均通过。每个场景有两个 10 秒窗口，查询侧为 32 并发，更新为每秒一次。两版本性能各测一整轮，差值不能归因给单一变量。候选版本功能回归 8/8 通过，当前参赛工作树采用基线。[候选功能回归](candidate/mysqltest.txt)

基线的静态及更新窗口内，Adapter 分别平均使用 2.81 与 3.07 核，seekdb 使用 0.27 与 0.33 核，压测驱动使用 2.38 与 2.27 核。Adapter 峰值 5.06 核，MySQL 的 1024 项监听队列最多采样到 1 项，Adapter 的 5 项监听队列最多采样到 6 项。整轮系统监听溢出计数增加 19 次。[CPU 和队列原始采样](c2-baseline/resources.jsonl)

## C3 分段复测

每个版本测了三轮有完整任务 ID 的探针，每轮包含三批 64 行突发写入。基线的提交到 ANN 可见 P99 为 250–298 ms，候选为 214–356 ms。候选两轮的尾延迟更低，另一轮更高，三个样本轮的中位延迟均高于各基线轮的中位延迟。提交到领取仍占最长一段。[六轮分段统计](c3-comparison.json)

## Adapter 容量诊断

| 并发 | HTTP 监听队列容量 | QPS | 查询 P99 | 系统监听溢出 |
|---:|---:|---:|---:|---:|
| 8 | 5 | 38.38 | 422 ms | 0 |
| 16 | 5 | 38.88 | 774 ms | 0 |
| 32 | 5 | 35.25 / 36.75 | 2,061 / 2,330 ms | 7 / 11 |
| 64 | 5 | 31.50 | 4,134 ms | 19 |
| 32 | 128 | 35.50 | 1,765 ms | 0 |
| 64 | 128 | 32.50 | 3,584 ms | 0 |

每个窗口使用相同静态查询集。提高队列容量后，32 和 64 并发的采样窗口都观察到溢出归零和 P99 下降，吞吐接近原容量。虚拟机在这些窗口内约 93%–99% 非空闲，seekdb 约占 0.22–0.26 核，Adapter 约占 1.86–3.51 核。此负载的吞吐上限主要出现在 Adapter、压测驱动及其共享的 CPU 资源上。队列容量变更仅用于诊断。[容量诊断明细](capacity/benchmark/capacity.json)

## 独立探针

[probe.py](probe.py) 从仓库根目录运行，传入 seekdb 二进制、全新输出目录、独立的数据库端口和 Mock 端口。`events.jsonl` 记录事件时序，`sql.jsonl` 保留 SQL、查询结果和执行计划。C3 的就绪时点来自 5 ms 间隔的轮询和 SQL 往返，ANN 可见时间使用首次观测。B3 保留实例数据目录，强制终止本次测试进程一次。分段时间可用 [summarize_c3.py](summarize_c3.py) 重新计算。

原版自测由 [run_official.py](run_official.py) 启动，CPU 和队列采样独立运行。队列容量实验使用同一固定数据和查询集，只在独立诊断进程中改变 HTTP 监听 backlog 和压测并发。

下面的命令从源码根目录运行，需要已编译的 seekdb、Python 3 和 PyMySQL。数据库与 Mock 的端口在运行前应空闲。

```bash
validation=tests/performance/multimodal_search/local_validation
binary="$PWD/build/bin/src/observer/seekdb"
results="$(mktemp -d)"

python3 "$validation/probe.py" "$binary" "$results/probe"
python3 "$validation/run_official.py" "$binary" "$results/instance" "$results/official"
python3 "$validation/summarize_c3.py" "$results/probe"

driver="$results/capacity-driver"
mkdir "$driver"
cp "$validation"/diagnostics/*.py "$driver/"
ln -s "$PWD/tests/performance/multimodal_search/benchmark/mock_ai.py" "$driver/mock_ai.py"
MM_BACKLOG_CONTROL="$results/adapter.pid" PYTHONPATH="$driver${PYTHONPATH:+:$PYTHONPATH}" \
  python3 tests/performance/multimodal_search/run_throughput_stack.py \
  --binary "$binary" --base-dir "$results/capacity-instance" --performance-dir "$driver"
```
