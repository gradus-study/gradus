"""Synthetic Responses events of a dialogue planner: one search, then the plan; plus the writer's reply."""

import json

WRITER_MARK = "You write the words a tutor says in a one-on-one chat"
REPLY = "二次函数就是形如 $f(x)=ax^2+bx+c$ 的函数，其中 $a\\ne 0$ [1]。如果 $a=0$，它还是二次函数吗？"
FOCUS = {"points": [{"label": "kp_0", "relation": "teach", "coverage": "partial",
                     "learner_said": "请讲解这个知识点。", "taught": "知识点的定义与一个例子。"}],
         "navigation": "stay"}


def tool_names(body):
    return [(tool.get("function") or tool).get("name") for tool in body.get("tools") or []]


def is_planner(body):
    return "submit_plan" in tool_names(body)


def default_plan(body):
    plan = {
        "reading": "The student asks for a definition; their prerequisite knowledge is unknown.",
        "point": "二次函数的定义", "shape": "Short explanation",
        "content_notes": "一般形式 $f(x)=ax^2+bx+c$；条件 $a\\ne 0$",
        "question_goal": "问学生 $a=0$ 时还是不是二次函数", "point_closed": "", "handoff": "none",
    }
    submit = next(tool for tool in body["tools"] if (tool.get("function") or tool)["name"] == "submit_plan")
    if "turn_focus" in (submit.get("function") or submit)["parameters"]["properties"]:
        plan["turn_focus"] = FOCUS
    return plan


def planning_events(body, plan=None):
    """The reply to one planner call; ``plan`` overrides fields of the submitted plan."""
    searched = any(item.get("type") == "function_call_output" for item in body.get("input") or [])
    if "search_material" in tool_names(body) and not searched:
        name, args = "search_material", {"material": "reference", "content": "二次函数的定义", "criteria": {
            "content_types": ["定义"], "discipline": None}}
    else:
        name, args = "submit_plan", {**default_plan(body), **(plan or {})}
    item = {"type": "function_call", "id": f"fc_{name}", "call_id": f"call_{name}", "name": name,
            "arguments": json.dumps(args, ensure_ascii=False)}
    return [{"type": "response.output_item.done", "output_index": 0, "item": item},
            {"type": "response.completed", "response": {"status": "completed", "output": [item]}}]


def model_reply(messages):
    """The reply to a call without tools: the dialogue writer's."""
    return REPLY
