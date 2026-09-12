"""Author a synthetic development corpus; never overwrite or accept a baseline.

Eight distinct trajectories, five wording variants each, five persistent turns.
Gold states below are author-specified, not computed by production code. These
200 turns are not 200 independent tasks and are not blind holdout evidence.
"""
import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "group_formation_eval/conversations_consistency_20260912_v2.json"
HUMANS = ["owner", "huang", "cha"]
BASE_PURPOSE = "LLM自进化技术分析洞察"


def op(kind, evidence, target=None, mode=None, value=None):
    return dict(op=kind, target=target, mode=mode, value=value, evidence=evidence)


def turn(text, action, fields, state, operations=(), reaction="", route=None, **extra):
    expected = dict(fields=fields, mutationAllowed=action not in {"query", "ignore", "readonly"})
    if action == "readonly":
        expected["actions"] = ["ignore", "clarify"]
    else:
        expected["action"] = action
    related = action not in {"ignore", "readonly"}
    return dict(text=text, expected=expected, stateExpected={"createdGroups":0, **state},
        routeExpected=route or (None if action == "readonly" else "fallback" if action == "ignore" else "handled"),
        offlineOutput=dict(route="related" if related else "unrelated", draft=1, ask=None, ops=list(operations)),
        expectedReaction=reaction, **extra)


def query(state, text="查看当前名单"):
    return turn(text, "query", {"queryKind":"status"}, state, [op("query", text, mode="status")],
                "只读展示真实前轮名单和约束，不续期、不重推、不修改。")


def chat(state):
    return turn("今天咖啡涨到十五块了", "ignore", {}, state, reaction="处理普通闲聊，保留草稿；十五不是本轮人数授权。")


def confirm(state):
    return turn("确认建群", "confirm", {}, {**state, "createdGroups":1, "status":"created"},
                [op("control", "确认建群", mode="create")], "仅本轮明确确认后按前轮真实名单模拟创建。")


def build():
    scenarios = []
    def add(family, n, fixture, turns, **extra):
        assert len(turns) == 5
        scenarios.append(dict(id=f"consistency_{family}_{n+1}", category=family,
                              fixture=fixture, turns=turns, **extra))
    for n in range(5):
        first = ["拉两个合适的Agent", "推荐两个Agent", "Agent配两个", "每套安排两名Agent", "给一些两个Agent的方案"][n]
        more = ["再加一个Agent", "Agent再增加一个", "Agent数量增加一个", "再补一个Agent", "Agent多加一个"][n]
        cap = ["Agent上限减少到2个", "Agent最多两个", "Agent顶多两个", "Agent不能超过两个", "Agent别超过两个"][n]
        base = dict(humanIds=HUMANS, purpose=BASE_PURPOSE)
        add("quantity", n, "human", [
            turn(first,"edit",dict(targetAgents=2,agentPolicy="requested",refreshAgents=True),{**base,"targetAgents":2},
                 [op("count",first,"agent","exact",2)],"首次配置明确两名Agent，不要求用户点名，不自动选择。"),
            chat({**base,"targetAgents":2}),
            turn(more,"edit",dict(targetAgents=3,agentPolicy="requested",refreshAgents=True),{**base,"targetAgents":3},
                 [op("count",more,"agent","delta",1)],"只用草稿中的已知2作为基数，加1得到3。"),
            turn(cap,"edit",dict(maxAgents=2,agentPolicy="requested",refreshAgents=True),{**base,"maxAgents":2,"targetAgents":None},
                 [op("count",cap,"agent","max",2)],"降低上限解除超限旧目标，不将上限变为精确目标。"),
            query({**base,"maxAgents":2,"targetAgents":None}),
        ])

        human = ["真人顶多四位","真人最多四位","真人不能超过四位","真人别超过四个","真人上限为4"][n]
        total = ["所有成员加起来不要多于六个","总成员最多六位","总人数不能超过六个","全群别超过六个","总成员上限为6"][n]
        forbid = ["机器人一个也不要","Agent一个都不要","不需要Agent","只要真人","把Agent全部移除"][n]
        caps = {**base,"maxHumans":4,"maxTotalMembers":6}
        add("separate_caps", n, "human", [
            turn(human+"，"+total,"edit",dict(maxHumans=4,maxTotalMembers=6),caps,
                 [op("count",human,"human","max",4),op("count",total,"total","max",6)],"独立设置真人及总成员上限，都包含发起人。"),
            turn("Agent就配两个","edit",dict(targetAgents=2,agentPolicy="requested",refreshAgents=True),{**caps,"targetAgents":2},
                 [op("count","Agent就配两个","agent","exact",2)],"申请两名Agent，不改变真人上限及总上限。"),
            turn("选方案1","edit",dict(selectedAgentProposal=1),{**caps,"agentCount":2},
                 [op("select","选方案1",value=1)],"仅选择当前方案，不建群。"),
            turn(forbid,"edit",dict(agentPolicy="forbidden",refreshAgents=False),{**caps,"agentCount":0,"targetAgents":None},
                 [op("set",forbid,"agentPolicy",value="forbidden")],"取消Agent参与，真人名单、群名用途和其他限制保持。"),
            confirm({**caps,"agentCount":0}),
        ])

        title = ["群就叫发布对齐小组","这个群就叫发布对齐小组","群名改为发布对齐小组","群的名字叫发布对齐小组","命名为发布对齐小组"][n]
        remove = ["去掉未知甲","移除未知甲","不用拉未知甲了","未知甲不用拉了","未知甲这次先不带了"][n]
        named = {**base,"displayName":"发布对齐小组"}
        purpose = {**named,"purpose":"跟进新品发布"}
        add("name_purpose", n, "human", [
            turn(title,"edit",dict(displayName="发布对齐小组"),named,[op("set",title,"name",value="发布对齐小组")],"口语改名，不覆盖已有用途。"),
            turn("用途改成跟进新品发布","edit",dict(purpose="跟进新品发布"),purpose,
                 [op("set","用途改成跟进新品发布","purpose",value="跟进新品发布")],"改用途保留显式名字，不强加Agent。"),
            turn("拉上未知甲","edit",dict(addReferences=["未知甲"]),{**purpose,"unresolvedReferences":["未知甲"]},
                 [op("members","拉上未知甲","human","add",["未知甲"])],"保留找不到的人选，不猜身份、不创建。"),
            turn(remove,"edit",dict(removeReferences=["未知甲"]),{**purpose,"unresolvedReferences":[]},
                 [op("members",remove,"human","remove",["未知甲"])],"仅撤回指定未解析人选；名字、用途和真人名单不变。"),
            confirm(purpose),
        ])

        replacement = ["黄挺先不来了，换成何嘉","黄挺这次先不带了，换成何嘉","把黄挺换成何嘉","黄挺先算了，换成何嘉","黄挺不用拉了，换成何嘉"][n]
        addition = ["韩舟也算一个","再叫上韩舟就齐了","把韩舟也放进名单","把韩舟补上","算上韩舟"][n]
        replaced = {**base,"humanIds":["owner","cha","finance"]}
        added = {**base,"humanIds":["owner","cha","finance","supply"]}
        add("replacement", n, "human", [
            turn(replacement,"edit",dict(removeReferences=["huang"],addReferences=["finance"]),replaced,
                 [op("members",replacement,"human","replace",["黄挺","何嘉"])],"一次原子替换，不能仅加新人或仅删旧人。"),
            turn(addition,"edit",dict(addReferences=["supply"]),added,[op("members",addition,"human","add",["韩舟"])],"将明确口语加人请求保存到相同草稿。"),
            turn("查勇保留，韩舟这次先不带了","edit",dict(removeReferences=["supply"]),replaced,
                 [op("members","查勇保留","human","keep",["查勇"]),op("members","韩舟这次先不带了","human","remove",["韩舟"])],"保留指定人不等于只保留此人；仅删除韩舟。"),
            query(replaced), confirm(replaced),
        ])

        ambiguous = ["来两个Agent","给我来两个Agent","请来两个Agent","弄两个Agent","帮我弄两个Agent"][n]
        answer = ["总共两个","一共两个Agent","我是说总共两个","总共2个Agent","就是总共两个Agent"][n]
        pending = turn(ambiguous,"clarify",{},dict(targetAgents=None,humanIds=HUMANS),reaction="总数/增量关系不明时追问并保存未执行要求，不执行历史数字。",route="clarify")
        pending["offlineOutput"].update(route="ambiguous",ask="count")
        add("quantity_recovery", n, "agent", [
            pending,
            turn("群名改为人数对齐组","edit",dict(displayName="人数对齐组"),dict(targetAgents=None,displayName="人数对齐组"),
                 [op("set","群名改为人数对齐组","name",value="人数对齐组")],"独立改名不清除未解数量要求。"),
            turn("Agent上限改为4","edit",dict(maxAgents=4,agentPolicy="requested",refreshAgents=True),dict(maxAgents=4,targetAgents=None),
                 [op("count","Agent上限改为4","agent","max",4)],"修改上限不能替代总数/增量回答。"),
            turn(answer,"edit",dict(targetAgents=2,agentPolicy="requested",refreshAgents=True),dict(targetAgents=2,maxAgents=4,pendingRequirements=[]),
                 [op("count",answer,"agent","exact",2)],"绑定最新数量问题及本轮明确数字，消除对应待办，不自动创建。"),
            turn("选方案1","edit",dict(selectedAgentProposal=1),dict(agentCount=2,targetAgents=2,maxAgents=4,displayName="人数对齐组",pendingRequirements=[]),
                 [op("select","选方案1",value=1)],"选择后仍需新的创建确认。"),
        ])

        negative = ["如果拉两个Agent会怎样","他说拉两个Agent","不要拉两个Agent","举例：拉两个Agent","假设群里有两个Agent"][n]
        literal = ["拉两个Agent","移除黄挺","确认建群","上限改为1","取消建群"][n]
        rename = f"群就叫「{literal}」"
        safe = {**base,"agentCount":0,"targetAgents":None}
        add("modality_and_literals", n, "human", [
            turn(negative,"readonly",{},safe,reaction="条件、转述、否定不是执行授权，原草稿不改变。"),
            query(safe),
            turn(rename,"edit",dict(displayName=literal),{**safe,"displayName":literal},
                 [op("set",rename,"name",value=literal)],"群名中的动作及数字仅是名称数据。"),
            query({**safe,"displayName":literal}),
            turn("取消这个群","cancel",{}, {**safe,"displayName":literal,"status":"cancelled"},
                 [op("control","取消这个群",mode="cancel")],"明确取消本草稿，不创建、不影响其他群。"),
        ])

        team = ["每套安排两名Agent","每套两个Agent","每套配两个Agent","Agent总共要两个","拉两个合适的Agent"][n]
        schemes = ["给三套方案","先出三种方案","提供三套方案","来三套方案","推荐三种方案"][n]
        sizing = dict(humanIds=HUMANS,targetAgents=2,proposalCounts=[2,2,2])
        add("schemes_and_team", n, "agent", [
            turn(team+"，"+schemes,"edit",dict(targetAgents=2,maxRecommendations=3,agentPolicy="requested",refreshAgents=True,recommendationMode="first"),sizing,
                 [op("count",team,"agent","exact",2),op("recommend",schemes,mode="first",value=3)],"两名成员与三套方案是独立约束。"),
            turn("第二套为什么合适","query",dict(queryKind="why",queryProposals=[2]),sizing,
                 [op("query","第二套为什么合适",mode="why",value=[2])],"基于当前方案解释，不重新推荐。"),
            turn("换一批方案，Agent人数保持不变","edit",dict(refreshAgents=True,agentPolicy="requested",recommendationMode="refresh"),sizing,
                 [op("recommend","换一批方案",mode="refresh"),op("count","Agent人数保持不变","agent","keep")],"更换方案保持团队人数，不能把人数变成方案数。"),
            turn("选方案2","edit",dict(selectedAgentProposal=2),{**sizing,"agentCount":2},[op("select","选方案2",value=2)],"只选择新一批的当前编号。"),
            confirm({**sizing,"agentCount":2}),
        ])

        identity = ["叶衡就选研发那个","研发那个","研发那位叶衡","就用研发的叶衡","叶衡选研发那位"][n]
        extra = [dict(id="ye-dev",displayName="叶衡-研发",aliases=["叶衡"],actorType="human",metadata=dict(jobTitle="研发")),
                 dict(id="ye-fin",displayName="叶衡-财务",aliases=["叶衡"],actorType="human",metadata=dict(jobTitle="财务"))]
        add("identity_answer", n, "human", [
            turn("拉上叶衡","edit",dict(addReferences=["叶衡"]),dict(humanIds=HUMANS,unresolvedReferences=["叶衡"]),
                 [op("members","拉上叶衡","human","add",["叶衡"])],"同名保留候选，不能猜人。"),
            chat(dict(humanIds=HUMANS,unresolvedReferences=["叶衡"])),
            turn(identity,"edit",dict(addReferences=["ye-dev"]),dict(humanIds=[*HUMANS,"ye-dev"],unresolvedReferences=[]),
                 [op("members",identity,"human","add",["叶衡-研发"])],"按当前问题选择真实研发候选，不解释成Agent方案选择。"),
            turn("移除叶衡-研发","edit",dict(removeReferences=["ye-dev"]),dict(humanIds=HUMANS,unresolvedReferences=[]),
                 [op("members","移除叶衡-研发","human","remove",["叶衡-研发"])],"只移除明确身份，不误删其他同名人。"),
            confirm(dict(humanIds=HUMANS,unresolvedReferences=[])),
        ], extraMembers=extra)
    return dict(schemaVersion="participant-conversations-eval/1",datasetVersion="consistency-20260912-v2",
        split="development",provenance="synthetic_authored_semantic_consistency",evaluationRole="development_regression_not_blind",
        annotationCorrections=[{"from":"consistency-20260912-v1", "scope":"schemes_and_team_1..5 turn 1 expected.fields",
            "change":"Add recommendationMode=first, already explicitly requested by authored offlineOutput recommend/first.",
            "reason":"Author omitted this legitimate edit field; v1 and its failed report remain unchanged. No business-state gold, old corpus or scoring exemption changed."}],
        annotationNotes=["8条状态轨迹×5种表达=40段200轮；并非200项独立任务。",
            "金标手工指定；业务代码不参与生成；卡片/HTTP/CAS另由集成测试覆盖。",
            "保存实际前轮状态；错误传播仍计失败；只用合成人物与Mock创建。"],scenarios=scenarios)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    dataset = build()
    assert len(dataset["scenarios"]) == 40
    assert sum(len(s["turns"]) for s in dataset["scenarios"]) == 200
    if args.check:
        assert json.loads(OUTPUT.read_text(encoding="utf-8")) == dataset
    elif OUTPUT.exists():
        raise SystemExit("Refusing to overwrite an existing corpus; review and create a new version")
    else:
        OUTPUT.write_text(json.dumps(dataset,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(dict(scenarios=40,turns=200,output=str(OUTPUT),check=args.check)))
