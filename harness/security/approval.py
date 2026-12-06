"""工具审批策略及单次调用的审批凭证。"""

import hashlib
import json
from dataclasses import asdict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from harness.runtime.state import State


class ApprovalExpired(ValueError):
    """审批所绑定的目标已改变，需要重新展示并确认操作。"""


def approval_binding(state: "State") -> str:
    """为队首调用生成审批标识，绑定任务、调用位置和原始参数。"""
    call = state.pending[0]
    fields = [state.approval_nonce, state.steps, len(state.messages), asdict(call)]
    if state.edit_preview is not None:
        fields.append(state.edit_preview["version"])
    encoded = json.dumps(fields, sort_keys=True)
    return hashlib.sha256(encoded.encode()).hexdigest()
