"""Selected/pending identity closure; no process launch or live project state."""
from contextlib import closing
import sqlite3
import unittest

from task_governance_tool import storage
from task_governance_tool import verification_runner_repository as repository


class RunnerInventoryScopeTests(unittest.TestCase):
    def fixture(self, *, terminal=False):
        connection = sqlite3.connect(':memory:')
        self.addCleanup(connection.close)
        connection.row_factory = sqlite3.Row
        for name in ('resolutions', 'attempts', 'observations', 'sandbox_events'):
            connection.execute(f'CREATE TABLE verification_runner_{name}('
                'project_id, task_id, target_generation, '
                'verification_runner_resolution_id, verification_runner_attempt_id, '
                'verification_runner_observation_id, verification_runner_sandbox_event_id, terminal_observation_id)')
        connection.execute("INSERT INTO verification_runner_resolutions(project_id,task_id,target_generation,verification_runner_resolution_id) VALUES('project','task',1,'resolution')")
        connection.execute("INSERT INTO verification_runner_attempts(project_id,task_id,target_generation,verification_runner_resolution_id,verification_runner_attempt_id) VALUES('project','task',1,'resolution','attempt')")
        if terminal:
            connection.execute("INSERT INTO verification_runner_observations(project_id,task_id,target_generation,verification_runner_resolution_id,verification_runner_attempt_id,verification_runner_observation_id) VALUES('project','task',1,'resolution','attempt','observation')")
            connection.execute("INSERT INTO verification_runner_sandbox_events(project_id,task_id,target_generation,verification_runner_attempt_id,verification_runner_sandbox_event_id,terminal_observation_id) VALUES('project','task',1,'attempt','cleanup','observation')")
        return connection

    def test_complete_pending_terminal_and_restart_edges_are_admitted(self):
        for terminal in (False, True):
            connection = self.fixture(terminal=terminal)
            repository._validate_runner_inventory_edges(connection, 'project')
            if terminal:
                connection.execute('DELETE FROM verification_runner_observations')
                connection.execute('UPDATE verification_runner_sandbox_events SET terminal_observation_id=NULL')
                repository._validate_runner_inventory_edges(connection, 'project')

    def batch_fixture(self):
        connection = self.fixture(terminal=True)
        for table in ('resolutions', 'attempts', 'observations', 'sandbox_events'):
            name = 'verification_runner_' + table
            row = dict(connection.execute('SELECT * FROM ' + name).fetchone())
            row['target_generation'] = 2
            for field in row:
                if field not in ('project_id', 'task_id', 'target_generation') and row[field] is not None:
                    row[field] += '-second'
            connection.execute('INSERT INTO ' + name + ' VALUES (' + ','.join('?' for _ in row) + ')',
                               tuple(row.values()))
        return connection

    def test_batch_reads_each_selected_generation_without_merging_its_identity(self):
        connection = self.batch_fixture()
        keys = (('project', 'task', 1), ('project', 'task', 2))
        selected = repository._selected_runner_rows(connection, keys[0], selected_generations=keys)
        self.assertEqual(len(selected), 4)
        for rows in selected:
            self.assertEqual(sorted(row['target_generation'] for row in rows), [1, 2])

    def test_batch_reverse_arms_retain_a_foreign_second_generation_endpoint(self):
        keys = (('project', 'task', 1), ('project', 'task', 2))
        for table in ('resolutions', 'attempts', 'observations', 'sandbox_events'):
            for field, value in (('project_id', 'foreign'), ('task_id', 'foreign'), ('target_generation', 3)):
                with self.subTest(table=table, field=field), closing(self.batch_fixture()) as connection:
                    connection.execute(f'UPDATE verification_runner_{table} SET {field}=? WHERE target_generation=2',
                                       (value,))
                    with self.assertRaises(storage.StorageError):
                        repository._selected_runner_rows(connection, keys[0], selected_generations=keys)

    def test_missing_or_conflicting_edges_never_prove_absence(self):
        mutations = (
            'DELETE FROM verification_runner_resolutions',
            'DELETE FROM verification_runner_attempts',
            'DELETE FROM verification_runner_observations',
            'DELETE FROM verification_runner_sandbox_events',
            'UPDATE verification_runner_sandbox_events SET terminal_observation_id=NULL',
            "UPDATE verification_runner_sandbox_events SET verification_runner_attempt_id='missing'",
            "UPDATE verification_runner_attempts SET verification_runner_resolution_id='missing'",
            "UPDATE verification_runner_observations SET verification_runner_resolution_id='missing'",
            'INSERT INTO verification_runner_attempts SELECT * FROM verification_runner_attempts',
            'INSERT INTO verification_runner_sandbox_events SELECT * FROM verification_runner_sandbox_events',
            'UPDATE verification_runner_attempts SET target_generation=1.5',
            "UPDATE verification_runner_attempts SET target_generation='1'",
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation), closing(self.fixture(terminal=True)) as connection:
                connection.execute(mutation)
                with self.assertRaises(storage.StorageError):
                    repository._validate_runner_inventory_edges(connection, 'project')

    def test_each_foreign_endpoint_is_seen_through_its_other_identity_arm(self):
        for table in ('resolutions', 'attempts', 'observations', 'sandbox_events'):
            for field, value in (('project_id', 'foreign'), ('task_id', 'foreign'), ('target_generation', 2)):
                with self.subTest(table=table, field=field), closing(self.fixture(terminal=True)) as connection:
                    connection.execute(f'UPDATE verification_runner_{table} SET {field}=?', (value,))
                    with self.assertRaises(storage.StorageError):
                        repository._validate_runner_inventory_edges(connection, 'project')
                    with self.assertRaises(storage.StorageError):
                        repository._selected_runner_rows(connection, ('project', 'task', 1))


if __name__ == '__main__':
    unittest.main()
