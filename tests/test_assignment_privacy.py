import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import make_mocked_request
from cryptography.fernet import Fernet

with patch.dict(os.environ, {
    'BOT_TOKEN': '123:fake', 'ADMIN_IDS': '[1]', 'GROUP_ID': '-100123',
    'DB_URL': 'sqlite+aiosqlite:///:memory:', 'SETTINGS_KEY': Fernet.generate_key().decode(),
}):
    from api import student, teacher, teacher_ai, teacher_settings
    from database.engine import async_session, engine, init_db
    from database.models import Student
    from plugins import student_bot
    from services import tutor, webapp_flow
    from services.dialogs import open_session, record_turn
    from services.settings import set_setting


SCENARIO = 'PRIVATE_KEY: the imaginary ticket costs seven shells.'
CONTEXT = 'PRIVATE_RUBRIC: award one point for asking about departure.'
ROLE = 'PRIVATE_ROLE: pretend to be a ticket clerk on Mars.'
DESCRIPTION = 'Ask when the next shuttle leaves.'


def request(tg_id=2, body=None):
    req = make_mocked_request('GET' if body is None else 'POST', '/')
    req['user'] = SimpleNamespace(tg_id=tg_id)
    if body is not None:
        req.json = AsyncMock(return_value=body)
    return req


class AssignmentPrivacyTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.exec_driver_sql(
                'CREATE TABLE tasks (id INTEGER PRIMARY KEY, title VARCHAR NOT NULL, '
                'content VARCHAR NOT NULL, created_at DATETIME)'
            )
            await conn.exec_driver_sql(
                'INSERT INTO tasks (id, title, content) VALUES (7, ?, ?)',
                ('Mars shuttle', SCENARIO),
            )
        await init_db()
        await set_setting('teacher_context', CONTEXT)
        await set_setting('ai_role', 'custom')
        await set_setting('ai_role_custom', ROLE)

    def assert_public(self, text):
        for secret in (SCENARIO, CONTEXT, ROLE):
            self.assertNotIn(secret, text)

    async def telegram_screen(self, action):
        callback = SimpleNamespace(
            data=f'stu:{action}', from_user=SimpleNamespace(id=2),
            message=object(), answer=AsyncMock(),
        )
        with patch.object(student_bot, 'clean_outside', new_callable=AsyncMock), patch.object(
            student_bot.chat_cleanup, 'answer', new_callable=AsyncMock,
        ) as answer:
            await student_bot.student_action(callback, bot=None)
            return answer.await_args.args[1]

    async def test_mini_app_keeps_legacy_content_private(self):
        data = json.loads((await student.state_view(request())).text)
        self.assertEqual(data['task']['id'], 7)
        self.assert_public(json.dumps(data, ensure_ascii=False))

    async def test_telegram_keeps_legacy_content_private(self):
        self.assert_public(await self.telegram_screen('task'))
        self.assert_public(await self.telegram_screen('role'))

    async def test_dialog_model_receives_legacy_content(self):
        brief = await tutor.load_brief()
        with patch.object(tutor.PolzaClient, 'chat', new_callable=AsyncMock) as chat:
            await tutor.ask_dialog(SimpleNamespace(id=10), 'What time?', brief)
        system = chat.await_args.args[1][0]['content']
        for secret in (SCENARIO, CONTEXT, ROLE):
            self.assertIn(secret, system)

    async def test_new_task_is_public_in_both_interfaces_and_private_in_model_input(self):
        created = await teacher.tasks_create_view(request(1, {
            'title': 'Mars shuttle', 'public_description': DESCRIPTION, 'content': SCENARIO,
        }))
        self.assertEqual(created.status, 200)
        task_id = json.loads(created.text)['id']
        data = json.loads((await student.state_view(request())).text)
        self.assertEqual(data['task']['id'], task_id)
        self.assertEqual(data['task']['public_description'], DESCRIPTION)
        self.assertEqual(data['role'], {'name': 'Своя роль'})
        self.assert_public(json.dumps(data, ensure_ascii=False))

        message = await self.telegram_screen('task')
        self.assertIn(DESCRIPTION, message)
        self.assert_public(message)
        role = await self.telegram_screen('role')
        self.assertIn('Своя роль', role)
        self.assert_public(role)

        brief = await tutor.load_brief()
        with patch.object(tutor.PolzaClient, 'chat', new_callable=AsyncMock) as chat:
            await tutor.ask_dialog(SimpleNamespace(id=10), 'What time?', brief)
        system = chat.await_args.args[1][0]['content']
        for text in (DESCRIPTION, SCENARIO, CONTEXT, ROLE):
            self.assertIn(text, system)

        tasks = json.loads((await teacher.tasks_list_view(request(1))).text)
        self.assertEqual(tasks['items'][0]['content'], SCENARIO)
        self.assertEqual((await teacher.tasks_list_view(request())).status, 403)
        context = json.loads((await teacher_settings.context_view(request(1))).text)
        self.assertEqual(context['context'], CONTEXT)
        ai = json.loads((await teacher_ai.ai_view(request(1))).text)
        self.assertEqual(ai['role']['text'], ROLE)

    async def test_publish_legacy_description_preserves_dialog_and_grading(self):
        async with async_session() as db:
            pupil = Student(tg_id=2, full_name='Fictional Pupil', topic_id=42)
            db.add(pupil)
            await db.commit()
        await set_setting('polza_api_key', 'fictional-key')
        dialog = await open_session(pupil.id, task_id=7, goal_id=None, goal_mode='normal', reply_limit=8)
        await record_turn(dialog.id, 'What time?', 'At four.')

        edit = request(1, {'public_description': DESCRIPTION})
        edit.match_info['task_id'] = '7'
        self.assertEqual((await teacher.task_description_view(edit)).status, 200)
        data = json.loads((await student.state_view(request())).text)
        self.assertEqual(data['dialog']['id'], dialog.id)
        self.assertEqual(data['task']['public_description'], DESCRIPTION)
        self.assert_public(json.dumps(data, ensure_ascii=False))

        await teacher.tasks_create_view(request(1, {
            'title': 'Next exercise', 'public_description': 'Ask for directions.',
            'content': 'PRIVATE_NEXT: point to the imaginary crater.',
        }))
        with (
            patch.object(tutor.PolzaClient, 'chat', new_callable=AsyncMock) as chat,
            patch.object(webapp_flow.topic_history, 'close_dialog', new_callable=AsyncMock),
        ):
            chat.return_value = '{"score": 5, "feedback": "Good question."}'
            bot = AsyncMock()
            bot.send_message.return_value = SimpleNamespace(message_id=100)
            result = await webapp_flow.finish_dialog(bot, pupil.tg_id)
        grading_input = chat.await_args.args[1][1]['content']
        for text in (DESCRIPTION, SCENARIO, CONTEXT, 'What time?'):
            self.assertIn(text, grading_input)
        self.assertNotIn('PRIVATE_NEXT', grading_input)
        self.assertIn('Good question.', result['report'])
        self.assert_public(result['report'])
