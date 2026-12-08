import asyncio

from fastapi.testclient import TestClient

from seek.agent.loop import load_history
from seek.agent.tasks import TaskManager
from seek.server import TOKEN, app


def test_http_message_and_image_delivery():
    headers = {"Authorization": f"Bearer {TOKEN}"}
    with TestClient(app) as client:
        task = client.post('/api/tasks', json={}, headers=headers).json()
        response = client.post(f"/api/tasks/{task['id']}/message", json={'text': 'hello'}, headers=headers)
        assert response.status_code == 200
        for _ in range(100):
            data = client.get(f"/api/tasks/{task['id']}", headers=headers).json()
            if any(e['type'] == 'message' and e.get('role') == 'assistant' for e in data['events']):
                break
            import time
            time.sleep(.02)
        assert any(e['type'] == 'message' and e.get('role') == 'assistant' for e in data['events'])
        # A real 1x1 PNG goes through upload and the authenticated message endpoint.
        png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII='
        upload = client.post('/api/upload', json={'name': 'sample.png', 'data': png}, headers=headers)
        assert upload.status_code == 200
        response = client.post(f"/api/tasks/{task['id']}/message", json={'text': 'describe this', 'attachments': [upload.json()['path']]}, headers=headers)
        assert response.status_code == 200


async def test_immediate_followup_before_agent_starts():
    manager = TaskManager()
    task = manager.create('rapid messages')
    try:
        assert await manager.send(task['id'], 'first') == 'started'
        # No event loop yield: _run has not installed self.agents yet.
        assert await manager.send(task['id'], 'second') == 'queued'
        await manager.running[task['id']]
        user_texts = [b.get('text') for m in load_history(task['id']) if m['role'] == 'user'
                      for b in m['content'] if b.get('type') == 'text']
        assert 'first' in user_texts and 'second' in user_texts
        assert task['id'] not in manager.pending
    finally:
        await manager.stop_all()
