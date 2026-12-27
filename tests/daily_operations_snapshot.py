"""Isolated SQLite integration test; no production DB or network calls."""
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class DailyOperationsSnapshotTest(unittest.TestCase):
    def test_auth_record_idempotency_and_failure_isolation(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {
            'DATABASE_URL': '', 'SHIMPYO_DB_PATH': str(Path(d) / 'test.sqlite3'),
            'SHIMPYO_ADMIN_PASSWORD': 'local-test-only',
            'SHIMPYO_SECRET_KEY': 'l' * 32,
            'SHIMPYO_DAILY_REMINDER_SECRET': 't' * 32,
        }):
            import server
            client = server.app.test_client()
            path = '/api/internal/daily-reminder'
            headers = {'X-Shimpyo-Reminder-Secret': 't' * 32}
            self.assertEqual(client.post(path).status_code, 403)
            self.assertEqual(client.post(path, headers={'X-Shimpyo-Reminder-Secret':'wrong'}).status_code, 403)
            with sqlite3.connect(server.DB) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='daily_operations_snapshot'").fetchone()[0], 0)
            # A delayed authenticated call records once, but never sends a reminder.
            late=datetime(2026,12,27,17,0,tzinfo=ZoneInfo('Asia/Seoul'))
            morning=late.replace(hour=9)
            with patch.object(server, 'datetime', wraps=datetime) as clock, patch.object(server, 'kakao_token', side_effect=AssertionError('Unexpected notification')):
                clock.now.return_value=late
                response=client.post(path, headers=headers)
                self.assertEqual(response.status_code,409)
                result=response.get_json()['operations_snapshot']
                self.assertEqual(result['status'],'recorded')
                self.assertEqual(result['active_program_count'],8)
                self.assertEqual(result['day'],'2026-12-27')
                duplicate=client.post(path,headers=headers).get_json()['operations_snapshot']
                self.assertEqual(duplicate['status'],'already_recorded')
                self.assertEqual(duplicate['checked_at'],result['checked_at'])
                clock.now.return_value=morning
                normal=client.post(path,headers=headers)
                self.assertEqual(normal.status_code,200)
                self.assertEqual(normal.get_json()['status'],'no_bookings')
                self.assertEqual(normal.get_json()['operations_snapshot']['status'],'already_recorded')
                with patch.object(server,'record_daily_operations_snapshot',return_value={'status':'unavailable'}):
                    self.assertEqual(client.post(path,headers=headers).get_json()['status'],'no_bookings')
                clock.now.return_value=late.replace(day=28)
                second=client.post(path,headers=headers).get_json()['operations_snapshot']
                self.assertEqual(second['status'],'recorded')
            with sqlite3.connect(server.DB) as conn:
                self.assertEqual(conn.execute('SELECT COUNT(*) FROM daily_operations_snapshot').fetchone()[0],2)
                for table in ('reservations','contact_inquiries','daily_reminder_delivery'):
                    self.assertEqual(conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0],0)
            with patch.object(server,'db',side_effect=sqlite3.OperationalError('test failure')):
                self.assertEqual(server.record_daily_operations_snapshot(late),{'status':'unavailable'})
            # Seed a local-only approved record and exercise the delivery claim.
            with sqlite3.connect(server.DB) as conn:
                conn.execute("INSERT INTO reservations(receipt,name,phone,program,day,slot,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",('LOCAL-TEST','Local test','0000000000','Local test','2026-12-27','10:00','approved',morning.isoformat(),morning.isoformat()))
            with patch.object(server,'datetime',wraps=datetime) as clock, patch.object(server,'kakao_token',return_value='local-only'), patch.object(server,'kakao_post',return_value={'result_code':0}) as send:
                clock.now.return_value=morning
                sent=client.post(path,headers=headers)
                self.assertEqual(sent.status_code,200)
                self.assertEqual(sent.get_json()['status'],'sent')
                self.assertEqual(sent.get_json()['operations_snapshot']['status'],'already_recorded')
                self.assertEqual(client.post(path,headers=headers).get_json()['status'],'already_processed')
                self.assertEqual(send.call_count,1)
            with sqlite3.connect(server.DB) as conn:
                self.assertEqual(conn.execute('SELECT COUNT(*) FROM reservations').fetchone()[0],1)
                self.assertEqual(conn.execute('SELECT COUNT(*) FROM daily_operations_snapshot').fetchone()[0],2)
            self.assertEqual(client.get('/healthz').status_code,200)
            self.assertEqual(len(client.get('/api/programs').get_json()),8)


if __name__ == '__main__':
    unittest.main()
