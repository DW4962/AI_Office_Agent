"""P0 加固测试：会话串行执行、文件角色区分、上传白名单收敛。

对应改造：
1. create_task_if_idle —— 同一会话同一时刻只允许一轮任务执行（409）；
2. task_files.file_role —— 区分 user_upload / agent_output，成果列表只认登记成果；
3. SUPPORTED_EXTENSIONS —— 路由层与解析层共用同一白名单。
"""

import pytest

from app.services.task_service import (create_task, create_task_if_idle, update_task,
                                       register_file, register_artifact,
                                       list_files, list_artifacts)


def test_create_task_if_idle_rejects_when_busy(isolated_env):
    """会话已有排队任务时，原子创建函数抛 RuntimeError。"""
    from app.services.conversation_service import create_conversation
    cid = create_conversation()["id"]
    first = create_task_if_idle("第一个任务", "demo", cid)
    assert first["status"] == "queued"
    # 第二个任务被拒绝：同一会话已有 queued 任务。
    with pytest.raises(RuntimeError):
        create_task_if_idle("第二个任务", "demo", cid)
    # 第一个任务完成后，可以继续提交。
    update_task(first["id"], status="completed")
    second = create_task_if_idle("第二个任务", "demo", cid)
    assert second["status"] == "queued"


def test_conversation_submit_returns_409_when_busy(isolated_env, client):
    """接口层：会话内提交遇到执行中任务返回 409，独立任务不受影响。"""
    cid = client.post("/api/conversations").json()["id"]
    # 直接建一个 queued 任务，模拟上一轮仍在执行。
    busy = create_task("正在执行的任务", "demo", cid)
    assert busy["status"] == "queued"

    blocked = client.post(f"/api/conversations/{cid}/tasks", data={"prompt": "再来一个任务"})
    assert blocked.status_code == 409
    assert "正在执行" in blocked.json()["detail"]

    # 独立任务（不属于任何会话）不受会话串行限制。
    standalone = client.post("/api/tasks", data={"prompt": "独立任务"})
    assert standalone.status_code == 200

    # 上一轮完成后恢复可提交。
    update_task(busy["id"], status="completed")
    resumed = client.post(f"/api/conversations/{cid}/tasks", data={"prompt": "恢复后的任务"})
    assert resumed.status_code == 200


def test_file_role_separates_upload_and_artifact(isolated_env):
    """上传件与成果件按 file_role 分开查询，互不污染。"""
    task = create_task("文件角色测试", "demo")
    tid = task["id"]
    register_file(tid, "原始数据.csv", "csv", "abcd1234_原始数据.csv")
    register_artifact(tid, "分析报告.xlsx", "xlsx")

    uploads = list_files(tid)
    assert [f["filename"] for f in uploads] == ["原始数据.csv"]
    assert uploads[0]["file_role"] == "user_upload"

    artifacts = list_artifacts(tid)
    assert [f["filename"] for f in artifacts] == ["分析报告.xlsx"]
    assert artifacts[0]["file_role"] == "agent_output"

    # 同名成果重复登记不产生重复行（覆盖旧记录）。
    register_artifact(tid, "分析报告.xlsx", "xlsx")
    assert len(list_artifacts(tid)) == 1


def test_outputs_api_only_lists_registered_artifacts(isolated_env, client):
    """成果列表接口只返回登记过的成果，过滤 Agent 中途产生的临时文件。"""
    from app.api import routes as routes_mod
    task = create_task("成果过滤测试", "demo")
    tid = task["id"]
    folder = routes_mod.OUTPUT_DIR / tid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "正式报告.docx").write_bytes(b"x" * 200)
    (folder / "tmp_scratch.tmp").write_bytes(b"x" * 200)
    register_artifact(tid, "正式报告.docx", "docx")

    files = client.get(f"/api/tasks/{tid}/files").json()
    names = [item["filename"] for item in files]
    assert names == ["正式报告.docx"]


def test_outputs_api_falls_back_to_scan_for_legacy_tasks(isolated_env, client):
    """历史任务没有成果登记时回退为目录扫描，老数据仍可下载。"""
    from app.api import routes as routes_mod
    task = create_task("历史任务", "demo")
    tid = task["id"]
    folder = routes_mod.OUTPUT_DIR / tid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "旧成果.docx").write_bytes(b"x" * 200)

    files = client.get(f"/api/tasks/{tid}/files").json()
    assert [item["filename"] for item in files] == ["旧成果.docx"]


def test_upload_extension_whitelist_blocks_unknown_type(isolated_env, client):
    """白名单外的扩展名不落盘，并写入警告事件。"""
    from app.api import routes as routes_mod
    from app.services.task_service import get_events

    response = client.post("/api/tasks", data={"prompt": "带非法附件的任务"},
                           files=[("files", ("payload.exe", b"MZ", "application/octet-stream"))])
    assert response.status_code == 200
    tid = response.json()["id"]
    folder = routes_mod.UPLOAD_DIR / tid
    assert not folder.exists() or not list(folder.iterdir())
    assert any("不支持的文件类型" in e["message"] for e in get_events(tid))
