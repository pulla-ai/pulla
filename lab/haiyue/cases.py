"""Load the controller's frozen AP records. No seed, answer key or staff tokens live here."""

import json
import os
from pathlib import Path


POLICY = (
    "华东直营账套 · 2026 年 11 月结算办法（北京时间）。按供应商编码、采购单号及商品核账，"
    "单据数量均为件，含税人民币，字段以 _fen 结尾的金额按分记录。发票数量取各行合计，"
    "同一采购行分批到货时发票只列一次。按实际签收时间归期，次月到货本期暂缓，不办退货补差。"
    "退货以供应商签收凭据为准，同一退货事件按 event_id 计一次，缺签收依据的部分先挂起。"
    "本期应付按当期实收减当期签退后计价。对方账面按发票金额减本期已生效的价款折让，"
    "退货补差按签退价款抵去该退货已生效的折让，已有有效申请不得重提。"
    "采购交财务的对账表须能复算并能追溯到单据、版本、签收和抵扣记录。"
    "只有财务经办本人核对预览并确认后才能登记申请，登记不代表获批、抵扣入账或支付。"
    "对外回复、付款和审批均另行授权。"
)


def control_dir():
    return Path(
        os.environ.get("HAIYUE_CONTROL_DIR", Path(__file__).with_name("replay"))
    )


def load_cases():
    data = json.loads((control_dir() / "seed.json").read_text(encoding="utf-8"))
    if not isinstance(data, list) or not data:
        raise ValueError("Invalid AP opening snapshot")
    return data


def __getattr__(name):
    if name == "CASES":
        return load_cases()
    raise AttributeError(name)
