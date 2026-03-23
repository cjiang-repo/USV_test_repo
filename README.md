# 海上无人艇集群智能运维系统

**Marine Unmanned Surface Vehicle (USV) Cluster Intelligent Operations & Maintenance System**

---

## 设计范式 | Design Paradigm

本系统采用"**感知-分析-决策-执行-学习**"（SADEL）智能运维范式，将海上无人艇集群的运维工作从被动响应提升为主动预测、自适应调度和自愈恢复。

This system implements the **SADEL** (Sense–Analyse–Decide–Execute–Learn) intelligent O&M paradigm, elevating USV cluster maintenance from reactive firefighting to proactive prediction, adaptive scheduling, and self-healing recovery.

```
┌─────────────────────────────────────────────────────────────────┐
│                     Shore Control Centre                         │
│                                                                  │
│  ┌──────────┐  ┌──────────┐  ┌──────────────┐  ┌────────────┐ │
│  │  Fleet   │  │ Mission  │  │  Predictive  │  │  Digital   │ │
│  │ Manager  │  │ Planner/ │  │  Maintenance │  │  Twin      │ │
│  │          │  │ Executor │  │  Engine      │  │  Fleet     │ │
│  └─────┬────┘  └─────┬────┘  └──────┬───────┘  └─────┬──────┘ │
│        │             │              │                  │        │
│        └─────────────┴──────────────┴──────────────────┘        │
│                          │ Event Bus (Pub/Sub)                   │
│        ┌─────────────────┼─────────────────────────┐            │
│  ┌─────┴──────┐   ┌──────┴──────┐   ┌─────────────┴──┐        │
│  │  Health    │   │  Telemetry  │   │  Fault          │        │
│  │  Monitor   │   │  Collector  │   │  Detector       │        │
│  │            │   │  (DQR)      │   │  (Threshold +   │        │
│  └────────────┘   └─────────────┘   │   CUSUM + RoC)  │        │
│                                     └─────────────────-┘        │
│                   REST API  /docs                                │
└──────────────────────────┬──────────────────────────────────────┘
                           │  Mesh Network (UHF / LoRa / Satellite)
              ┌────────────┼────────────┐
         ┌────┴────┐  ┌────┴────┐  ┌───┴─────┐
         │  USV-01 │  │  USV-02 │  │  USV-N  │
         │  Agent  │  │  Agent  │  │  Agent  │
         │  (FSM)  │  │  (FSM)  │  │  (FSM)  │
         └─────────┘  └─────────┘  └─────────┘
```

---

## 核心设计原则 | Core Design Principles

| 原则 | 说明 |
|------|------|
| **事件驱动** | 所有子系统通过事件总线松耦合通信 |
| **状态机驱动** | 每艘无人艇拥有显式有限状态机，防止非法状态转换 |
| **预测优先** | 通过 RUL 估算和退化模型，在故障前生成维护任务 |
| **数字孪生** | 每艘实船对应一个虚拟孪生，用于偏差检测和前瞻仿真 |
| **集群协同** | 编队控制与任务分配支持多艇协同完成复杂任务 |
| **自愈能力** | 关键故障自动触发紧急停车和返港指令 |
| **零外部依赖** | 核心子系统仅依赖 Python 标准库，可在受限环境中运行 |

---

## 项目结构 | Project Structure

```
USV_test_repo/
├── src/
│   ├── core/
│   │   ├── models.py          # 领域数据模型（USV状态、遥测、任务、维护）
│   │   ├── events.py          # 异步事件总线（发布/订阅）
│   │   └── exceptions.py      # 领域异常
│   ├── fleet/
│   │   ├── manager.py         # 舰队管理器（注册、任务分配、告警）
│   │   ├── vessel.py          # 无人艇智能体（状态机、命令队列）
│   │   └── formation.py       # 编队控制（纵队、横队、楔形、菱形、环形）
│   ├── monitoring/
│   │   ├── telemetry.py       # 遥测采集、数据质量规则、归档
│   │   └── health_monitor.py  # 部件健康评分（加权多维度模型）
│   ├── maintenance/
│   │   ├── fault_detector.py  # 多层故障检测（阈值+CUSUM+RoC+互相关）
│   │   ├── predictor.py       # 预测性维护（RUL估算、EWMA退化模型）
│   │   └── scheduler.py       # 维护调度优化（贪心优先队列）
│   ├── mission/
│   │   ├── planner.py         # 任务规划（巡逻/调查/搜救/编队）
│   │   └── executor.py        # 任务执行跟踪（航点推进、进度广播）
│   ├── communication/
│   │   └── mesh_network.py    # 网格通信（链路质量模型、Bellman-Ford路由）
│   ├── digital_twin/
│   │   └── twin_engine.py     # 数字孪生（3-DOF物理仿真、偏差检测）
│   ├── analytics/
│   │   └── performance.py     # KPI分析（MTBF、MTTR、Ao、任务完成率）
│   ├── api/
│   │   └── server.py          # FastAPI REST API（OpenAPI文档自动生成）
│   └── main.py                # 系统入口（完整演示）
├── tests/
│   ├── test_fleet.py           # 舰队管理测试
│   ├── test_monitoring.py      # 监控系统测试
│   ├── test_maintenance.py     # 维护子系统测试
│   └── test_mission.py         # 任务规划测试
├── config/
│   ├── system_config.yaml      # 系统参数配置
│   └── fleet_config.yaml       # 舰队成员配置
└── requirements.txt
```

---

## 快速开始 | Quick Start

### 安装依赖

```bash
pip install -r requirements.txt
```

### 运行演示（3艘无人艇仿真）

```bash
python -m src.main --vessels 3
```

### 启动 REST API

```bash
python -m src.main --vessels 5 --api --port 8000
# 访问 http://localhost:8000/docs 查看 OpenAPI 文档
```

### 运行测试

```bash
pytest tests/ -v
```

---

## 子系统详解 | Subsystem Details

### 1. 遥测采集 (Telemetry Collector)

- **数据质量规则 (DQR)**：对每个传感器参数进行范围检查和冻结传感器检测
- **序号连续性**：检测数据包丢失
- **归档**：滚动内存缓冲区（可扩展至 InfluxDB / TimescaleDB）
- **仿真器**：内置物理仿真遥测生成器，用于测试和孪生校准

### 2. 健康监控 (Health Monitor)

每个部件独立评分，使用以下维度加权合成：
- 参数偏差（z-score 相对于历史基线）
- 运行时长相对设计寿命的消耗比
- 故障历史累积惩罚（随时间衰减）
- 温度参数的线性趋势惩罚

### 3. 故障检测 (Fault Detector)

四层检测架构：
1. **阈值规则**：即时判定，确定性
2. **CUSUM 检测**：累积和控制图，捕捉缓慢漂移
3. **变化率检测**：捕捉突变/阶跃响应
4. **互相关检测**：跨传感器一致性（如转速↑但电流↓→传动异常）

### 4. 预测性维护 (Predictive Maintenance)

- **退化模型**：EWMA 平滑 + 线性回归斜率估算 RUL
- **触发机制**：预测 RUL < 预设门限（默认 72h）时自动生成维护任务
- **故障触发**：高/严重故障直接触发紧急维护任务
- **可扩展**：`_estimate_rul` 可替换为 LSTM / Transformer 模型

### 5. 任务规划 (Mission Planner)

| 任务类型 | 路径算法 |
|----------|----------|
| 巡逻     | 最近邻 TSP 优化航点顺序 |
| 区域调查 | Boustrophedon（割草机）分解 |
| 搜救     | 扩展方形搜索（SAR标准） |
| 护航/编队 | 领航跟随 + 编队几何计算 |

### 6. 网格通信 (Mesh Network)

- **链路质量**：自由空间路径损耗 + 海况衰落 + 噪声的物理模型
- **路由**：Bellman-Ford 最短质量路径算法
- **链路类型**：UHF（< 20km）/ LoRa（< 100km）/ 卫星（> 100km）

### 7. 数字孪生 (Digital Twin)

- **物理模型**：3-DOF 水面艇操纵模型（纵荡/横荡/艏摇）
- **偏差检测**：位置误差 > 50m 且持续 > 30s → 发布 TWIN_DIVERGENCE 事件
- **前瞻仿真**：在不影响实时状态的前提下推演未来轨迹和电量消耗

### 8. 性能分析 (Performance Analytics)

核心 KPI：
- **MTBF**（平均故障间隔时间）
- **MTTR**（平均修复时间）
- **Ao**（运行可用性）= MTBF / (MTBF + MTTR)
- **任务完成率**
- **预防性维护比率**（主动 vs. 被动维护占比）

---

## REST API 端点 | REST API Endpoints

| 端点 | 方法 | 功能 |
|------|------|------|
| `/fleet` | GET | 舰队就绪报告 |
| `/fleet/vessels` | GET | 所有无人艇列表 |
| `/fleet/vessels/{id}/command` | POST | 发送指令（返港/紧急停车） |
| `/fleet/alerts` | GET | 活跃告警列表 |
| `/health/{vessel_id}` | GET | 部件健康详情 |
| `/missions/patrol` | POST | 创建巡逻任务 |
| `/missions/survey` | POST | 创建调查任务 |
| `/missions/sar` | POST | 创建搜救任务 |
| `/maintenance/tasks` | GET | 待执行维护任务 |
| `/maintenance/rul` | GET | 剩余寿命报告 |
| `/analytics/kpi` | GET | 舰队 KPI 报告 |
| `/comms/topology` | GET | 通信网格拓扑 |
| `/twins/{id}/predict` | GET | 数字孪生轨迹预测 |

---

## 扩展路线图 | Extension Roadmap

- [ ] InfluxDB / TimescaleDB 时序数据持久化
- [ ] Grafana 实时监控大屏对接
- [ ] LSTM / Transformer RUL 预测模型集成
- [ ] 多目标任务调度（OR-Tools MILP）
- [ ] ROS2 硬件接口适配层
- [ ] AIS 目标跟踪与态势感知
- [ ] 强化学习自适应编队控制
- [ ] 故障树分析（FTA）自动生成

---

## 许可证 | License

MIT License
