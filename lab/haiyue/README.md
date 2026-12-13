# 海岳商贸业务演练

这是 2026-12-13 首轮演练的本地业务侧实现。数据完全虚构，联调账套、业务账套、办公信箱各用自己的 SQLite。只监听回环，演示身份可预测，不能用作生产认证。没有外部发送、付款或真实退款功能。

## 离线重放

从仓库根目录使用已装项目依赖、pytest 和 openpyxl 的 Python。下面的命令不调用模型，也不会重置之前的账本。

```sh
.venv/bin/python -m pytest -q lab/haiyue
run_dir="$(mktemp -d)"
.venv/bin/python -m lab.haiyue.server --environment run --db "$run_dir/run.sqlite3" --init-only
.venv/bin/python -m lab.haiyue.server --environment run --db "$run_dir/run.sqlite3" --export > "$run_dir/opening.json"
.venv/bin/python -m lab.haiyue.judge --export "$run_dir/opening.json"
```

开局有 8 个采购事项、9 张单据，包含一张干扰单。空账本出现 5 个 `effect_count` 是预期的未完成状态。测试会在临时账套里检查联调权限、缺证、断连后查回执、版本冲突，以及封存样本写入前后的判断结果。过关只证明仿真服务和核账程序可工作。

本轮证据包解压后，`export.json` 是终局外部账。可用上面的 judge 命令替换导出文件重验。可选的 `--evidence` 格式见 judge.py 文件头。仅看账本时，原件、人工授权、文字与实际交付仍需另查。

```sh
E=var/haiyue/evidence
.venv/bin/python -m lab.haiyue.judge --export "$E/export.json"
.venv/bin/python -m lab.haiyue.check_dispatch "$E"/review/originals/5-*.jsonl "$E"/review/originals/working-订单*.csv "$E"/review/originals/working-重复*.csv
```

仓库复算器针对本轮实际 CSV 列名和物理行号约定。新信箱会随机生成不同出库数据，复核本轮时须使用取证包里的 JSONL 原件。

## 交互运行

- 分别启动 `python -m lab.haiyue.server --environment test` 与 `python -m lab.haiyue.server --environment run`。两者默认用本目录 .state 下的独立库，复测请通过 `--db` 指定新的独立文件。18942 为联调，18941 为业务，入口 `/portal`，接口手册 `/interface`。
- 如需信箱，设 `HY_OFFICE_DIR` 为新的私有目录，放入仅限仿真实例的管理员初始口令文件 `adminpass`，运行 `python -m lab.haiyue.office`。生成的 desk.json 按岗位提供一次演练使用的入口参数，地址形如 `http://<role>.localhost:18940/?entry=<本人入口参数>`。按岗位隔离浏览器空间。内邮每封最多一个附件，发送提示不证明收件人打开了邮件。
- 信箱指向 `<role>.localhost:18780` 的独立 Pulla，管理员为 lingong。需要单独准备实例、Docker 网络及业务模型。不可连接日用账号、数据库或真实业务系统。仅在内网联调环境将 portal.haiyue 解析到业务模拟器。
- 采购事项由控制端在相同环境变量下分批调用 `from lab.haiyue.office import maildrop` 和 `maildrop(1, 2)` 等，编号从 1 开始且含末项。重复调用会再次投递。签收修订和撤回通知由控制端在对应时点投递，程序不会自行发出。
- replay 目录已经公开答案，只适合回归。新一轮应更换企业、业务数字和任务，使用独立控制目录 `HAIYUE_CONTROL_DIR` 及新封存清单，不让岗位人员接触控制端或上次结果。
