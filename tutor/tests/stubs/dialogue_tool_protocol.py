"""Synthetic Responses events of a dialogue planner: one search, then the plan; plus the writer's reply."""

import json

from plans import plan_calls, teaching_plan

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
    plan = teaching_plan("quadratic function (new: 二次函数): general form $f(x)=ax^2+bx+c$; condition $a\\ne 0$",
                         asks="whether they see that $a=0$ is no longer quadratic", shape="Short explanation")
    write = next(tool for tool in body["tools"] if (tool.get("function") or tool)["name"] == "write_outline")
    if "turn_focus" in (write.get("function") or write)["parameters"]["properties"]:
        plan["turn_focus"] = FOCUS
    return plan


def planning_events(body, plan=None):
    """The reply to one planner call; ``plan`` overrides fields of the plan it writes and submits."""
    searched = any(item.get("type") == "function_call_output" for item in body.get("input") or [])
    if "search_material" in tool_names(body) and not searched:
        return call_events(("search_material", {"material": "reference", "content": "二次函数的定义", "criteria": {
            "content_types": ["定义"], "discipline": None}}))
    return plan_events({**default_plan(body), **(plan or {})})


def plan_events(plan):
    """A reply that outlines, fills and submits ``plan``."""
    return call_events(*plan_calls(plan))


def call_events(*calls):
    """A streamed reply with these ``(name, arguments)`` calls."""
    items = [{"type": "function_call", "id": f"fc_{name}", "call_id": f"call_{name}", "name": name,
              "arguments": json.dumps(args, ensure_ascii=False)} for name, args in calls]
    return [*({"type": "response.output_item.done", "output_index": index, "item": item}
              for index, item in enumerate(items)),
            {"type": "response.completed", "response": {"status": "completed", "output": items}}]


def model_reply(messages):
    """The reply to a call without tools: the dialogue writer's."""
    return REPLY
