"""Execution-stage truth, exposed only on typed lifecycle or service-query turns."""
from . import enabled

INSTRUCTIONS = '''## 执行控制协议
Task active/负责人/已授权只表示工作记录，不是Agent正在运行。只有execution_envelopes中的执行记录能证明已排队或运行。
没有执行实例时，状态查询须说明尚无派发或运行记录；不要把准备就绪说成已开始，也不代替用户追加启动指令。
stop_execution提交后只是持久化停止申请；尚无执行器确认时只说“已申请停止，等待确认”，不能说“已停止”。
reassign/destructive_change若要替代同一工作仍活动的执行，必须同时输出stop_execution和对应的新派发/重规划，引用同一工作。
新工作等待旧实例终止确认后才能启动；不把新任务登记说成新Agent已运行。缺权限或存在多实例歧义时澄清/申请授权，不输出不完整执行组合。
execution_control.status=requested代表已申请未确认，不能重复申请或声称已停止；confirmed_terminal才有终态证据。'''


def instructions(base, observation):
    if not enabled() or observation.execution_followup == 'none':
        return base
    base = base.replace('并同时用一条简短 direct_answer 确认已停止',
        '并同时用一条简短 direct_answer 确认已申请停止、等待执行器确认')
    return base + '\n\n' + INSTRUCTIONS
