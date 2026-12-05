# 11:39 决赛自测复核

依据本对话 11:39 的复盘、A1–C3 验收表和仓库自测说明。本轮在同一 6 vCPU ARM64 Linux 虚拟机上复测 `ddd4a80`。原版功能测试 8/8 通过，静态和持续更新性能门槛均通过。正式提测次数为 0。[仓库自测说明](../../STUDENT_GUIDE.md) · [功能日志](current/mysqltest.txt) · [原版结果](current-summary.json)

| 项目 | 本机验收结果 |
|---|---|
| A1 导入与向量 | CSV、JSONL、Parquet 字段和行数通过，文本、图片和缺失输入通过。 |
| A2 检索路线 | 文搜图、以图搜图及图文联合 TopK 均与手算一致。 |
| A3 权限与 RRF | 无权访问的最近邻从候选中排除，两路第二通过等权融合排到第一。 |
| B1 MVCC 与索引 | 双会话验证提交、回滚及 ANN 的新旧版本可见性。 |
| B2 乱序与对象身份 | 旧请求最后返回。更新和删除后复用同一主键、同一业务版本时，当前行、向量和 ANN 仍返回新版。 |
| B3 故障恢复 | 强制重启后以原请求 ID、新租约重新领取，正确向量 2.29 秒内重新可搜。11:39 基线为 300.30 秒。 |
| C1 静态性能 | 44.85 QPS，查询 P99 为 1.54 秒。 |
| C2 持续更新 | 35.15 QPS，查询 P99 为 1.94 秒，就绪 P99 为 963 ms。20/20 写入、10/10 就绪探针通过。 |
| C3 更新到可搜索 | 64 行突发，提交到 ANN 可搜 P99 为 156 ms，提交到 worker 领取的分段 P99 为 152 ms。 |

两个原版场景的最差分桶 Recall 和 nDCG 均为 1.00，查询错误率和候选审计违规数均为 0。11:39 的基线记录为静态 44.05 QPS、持续更新 43.35 QPS。此前同机反序对照的更新吞吐差方向相反，本轮数据支持继续关注 C2，持续性能收益仍需多轮验证。[反例时序](current/probe/events.jsonl) · [反例 SQL](current/probe/sql.jsonl) · [C3 分段](current-c3.json) · [第二轮第一组](round2-c2/prior-summary.json) · [第二轮反序组](round2-c2/original-summary.json) · [固定速率结果](round2-c2/fixed-summary.json)

## C3 调度查询试验

试验将中央任务表的查询改成每种状态沿现有索引取一行，再选最早可执行任务。64 行样本的执行计划从带回表的范围扫描变成三个覆盖索引的 LIMIT 1。独立正确性探针通过，包括 B2 和 B3。每个突发规模按基线、候选、候选、基线的顺序交错运行，每次含三个批次。[执行计划](schedule/plans.txt) · [候选验证](schedule/verification/events.jsonl)

| 批次大小 | 基线提交到 ANN P99 | 候选提交到 ANN P99 |
|---|---:|---:|
| 64 行 | 159–173 ms | 151–158 ms |
| 256 行 | 606–757 ms | 745–869 ms |

64 行小幅改善，256 行两轮的中位结果和最差结果均恶化。因此撤回候选代码并保留实验补丁。后续 C3 应优先测领取冲突、重试与队列深度的关系，同时用更大批次检验结果。[交错复测分段](schedule/repeat/comparison.json) · [候选补丁](schedule/bounded-scan.patch)

## C1 和 C2 的性能边界

原版自测静态及更新窗口，seekdb 平均使用 0.26 和 0.48 核，Adapter 平均使用 2.71 和 2.90 核，驱动平均使用 2.80 和 2.39 核。复用连接后直跑同一套静态检索 SQL，同时保留每次请求的一致性快照和结果合法性检查。1、2、4、8 并发分别测得 246、374、516、638 QPS，8 并发时 seekdb 约 5 核、请求 P99 为 40.78 ms。每档测六秒，这组数据是 SQL 层容量测量。最高并发仍有吞吐增幅，最终容量上限仍待测。[原版 CPU 采样](current/original/resources.jsonl) · [直连结果](sql-only/benchmark/sql-only.json) · [诊断脚本](sql-only.py)

端到端提速应优先定位 Adapter 新建 MySQL 连接、会话初始化以及压测驱动的开销。优化是否计入官方成绩取决于评测端采用的 Adapter。C2 和 C3 的收益仍应以原版自测与同机复测为准。

## 复现实验

从源码根目录运行，使用 Linux、PyMySQL 和已构建的 seekdb。C3 的基线和候选需分别构建。同机交错运行时为每次探针提供新的输出目录。执行计划探针复用同目录的突发探针配置。

```bash
audit=tests/performance/multimodal_search/local_validation/audit-1139
binary="$PWD/build/bin/src/observer/seekdb"
results="$(mktemp -d)"

python3 "$audit/burst_probe.py" "$binary" "$results/correctness" --recovery-timeout 10
python3 "$audit/burst_probe.py" "$binary" "$results/burst" --only c3 --large-burst 256
python3 "$audit/task-schedule-plans.py" "$binary" "$results/plans"

driver="$results/sql-driver"
mkdir "$driver"
cp "$audit/sql-only.py" "$driver/throughput.py"
ln -s "$PWD/tests/performance/multimodal_search/benchmark/mock_ai.py" "$driver/mock_ai.py"
python3 tests/performance/multimodal_search/run_throughput_stack.py \
  --binary "$binary" --base-dir "$results/instance" --performance-dir "$driver"
```
