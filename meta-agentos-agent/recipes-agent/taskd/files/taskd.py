#!/usr/bin/env python3
"""AgentOS Long-Running Task Supervisor.

Manages background tasks: create, list, cancel, track lifecycle.
Tasks can be one-shot commands, scheduled jobs, or long-running
agent workflows.

Spec §5.4:
  - restart policies
  - resource budgets per task
  - task audit events

D-Bus interface: org.agentos.Taskd
  Methods:
    Health()                         → (status, details, uptime)
    CreateTask(name, type, config)   → JSON {task_id, ...}
    ListTasks()                      → JSON array
    GetTask(task_id)                 → JSON task or null
    CancelTask(task_id)              → bool
    PauseTask(task_id)               → bool
    ResumeTask(task_id)              → bool
    GetStats()                       → JSON stats
"""

import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib
import json
import time
import uuid
import logging

logging.basicConfig(level=logging.INFO, format='%(name)s: %(message)s')
logger = logging.getLogger('taskd')

# Task states
STATE_PENDING = 'pending'
STATE_RUNNING = 'running'
STATE_PAUSED = 'paused'
STATE_COMPLETED = 'completed'
STATE_FAILED = 'failed'
STATE_CANCELLED = 'cancelled'

# Task types
TYPE_ONESHOT = 'oneshot'        # run once
TYPE_SCHEDULED = 'scheduled'    # run on interval
TYPE_AGENT = 'agent'            # agent workflow (calls agentd.Chat)

MAX_TASKS = 50
MAX_TASK_HISTORY = 200  # keep this many completed/cancelled tasks


class Task:
    """A managed background task."""

    def __init__(self, name, task_type, config):
        self.task_id = str(uuid.uuid4())[:8]
        self.name = name
        self.task_type = task_type  # oneshot, scheduled, agent
        self.config = config
        self.state = STATE_PENDING
        self.created_at = time.time()
        self.started_at = None
        self.completed_at = None
        self.error = None
        self.result = None
        self.retries = 0
        self.max_retries = config.get('max_retries', 3)
        self.interval_seconds = config.get('interval_seconds', 0)
        self.timer_id = None  # GLib timer source ID
        self.run_count = 0

    def to_dict(self):
        """Serialize task to dict."""
        d = {
            'task_id': self.task_id,
            'name': self.name,
            'type': self.task_type,
            'state': self.state,
            'created_at': self.created_at,
            'started_at': self.started_at,
            'completed_at': self.completed_at,
            'retries': self.retries,
            'max_retries': self.max_retries,
            'run_count': self.run_count,
        }
        if self.error:
            d['error'] = self.error
        if self.result:
            d['result'] = self.result[:1000]  # truncate large results
        if self.interval_seconds:
            d['interval_seconds'] = self.interval_seconds
        return d


class TaskSupervisor(dbus.service.Object):
    """D-Bus service for task supervision."""

    IFACE = 'org.agentos.Taskd'

    def __init__(self, bus):
        self._start_time = time.monotonic()
        self._bus = bus
        self._bus_name = dbus.service.BusName(self.IFACE, bus)
        super().__init__(self._bus_name, '/org/agentos/Taskd')

        self._tasks = {}  # task_id -> Task
        self._stats = {
            'tasks_created': 0,
            'tasks_completed': 0,
            'tasks_failed': 0,
            'tasks_cancelled': 0,
        }

        logger.info('registered on D-Bus')

    def _get_proxy(self, bus_name, obj_path):
        """Get a D-Bus proxy."""
        try:
            return self._bus.get_object(bus_name, obj_path)
        except dbus.DBusException:
            return None

    def _emit_audit(self, event_type, data):
        """Emit audit event to auditor."""
        try:
            proxy = self._get_proxy('org.agentos.Auditor',
                                    '/org/agentos/Auditor')
            if proxy:
                iface = dbus.Interface(proxy, 'org.agentos.Auditor')
                event = dict(data)
                event['event'] = event_type
                event['source'] = 'taskd'
                iface.LogEvent(json.dumps(event))
        except Exception:
            pass

    # ── Task Execution ────────────────────────────────────────

    def _execute_task(self, task):
        """Execute a task based on its type."""
        task.state = STATE_RUNNING
        task.started_at = time.time()
        task.run_count += 1

        self._emit_audit('task.started', {
            'task_id': task.task_id,
            'name': task.name,
            'type': task.task_type,
            'run_count': task.run_count,
        })

        try:
            if task.task_type == TYPE_AGENT:
                result = self._run_agent_task(task)
            elif task.task_type == TYPE_ONESHOT:
                result = self._run_oneshot_task(task)
            elif task.task_type == TYPE_SCHEDULED:
                result = self._run_scheduled_task(task)
            else:
                result = 'unknown task type: %s' % task.task_type
                task.state = STATE_FAILED
                task.error = result
                return

            task.result = result
            task.state = STATE_COMPLETED
            task.completed_at = time.time()
            self._stats['tasks_completed'] += 1

            self._emit_audit('task.completed', {
                'task_id': task.task_id,
                'name': task.name,
                'duration_seconds': task.completed_at - task.started_at,
                'success': True,
            })

            logger.info('task %s (%s) completed', task.task_id, task.name)

        except Exception as e:
            task.error = str(e)
            task.retries += 1
            logger.error('task %s failed: %s (retry %d/%d)',
                         task.task_id, e, task.retries, task.max_retries)

            if task.retries < task.max_retries:
                # Schedule retry after backoff
                backoff = min(30, 2 ** task.retries)
                task.state = STATE_PENDING
                GLib.timeout_add_seconds(backoff,
                                         lambda: self._execute_task(task))
            else:
                task.state = STATE_FAILED
                task.completed_at = time.time()
                self._stats['tasks_failed'] += 1

                self._emit_audit('task.failed', {
                    'task_id': task.task_id,
                    'name': task.name,
                    'error': str(e),
                    'retries': task.retries,
                })

    def _run_agent_task(self, task):
        """Run an agent task by calling agentd.Chat."""
        prompt = task.config.get('prompt', '')
        session_id = task.config.get('session_id', '')

        if not prompt:
            raise ValueError('agent task requires "prompt" in config')

        proxy = self._get_proxy('org.agentos.Agentd',
                                '/org/agentos/Agentd')
        if proxy is None:
            raise RuntimeError('agentd unavailable')

        iface = dbus.Interface(proxy, 'org.agentos.Agentd')
        result_json = iface.Chat(session_id, prompt)
        result = json.loads(str(result_json))

        if result.get('error'):
            raise RuntimeError(result['error'])

        return result.get('response', '')

    def _run_oneshot_task(self, task):
        """Run a oneshot task (basic command execution placeholder).

        For v0.1, oneshot tasks call agentd with their command as a prompt.
        Future: direct command execution in sandbox.
        """
        command = task.config.get('command', '')
        if not command:
            raise ValueError('oneshot task requires "command" in config')

        # For safety, route through agentd
        proxy = self._get_proxy('org.agentos.Agentd',
                                '/org/agentos/Agentd')
        if proxy is None:
            raise RuntimeError('agentd unavailable')

        iface = dbus.Interface(proxy, 'org.agentos.Agentd')
        result_json = iface.Chat('', command)
        result = json.loads(str(result_json))

        if result.get('error'):
            raise RuntimeError(result['error'])

        return result.get('response', '')

    def _run_scheduled_task(self, task):
        """Run one iteration of a scheduled task."""
        # Execute the same as oneshot/agent
        if task.config.get('prompt'):
            return self._run_agent_task(task)
        elif task.config.get('command'):
            return self._run_oneshot_task(task)
        else:
            raise ValueError('scheduled task needs "prompt" or "command"')

    def _schedule_task(self, task):
        """Set up periodic execution for a scheduled task."""
        interval = task.interval_seconds
        if interval <= 0:
            interval = 60  # default 1 minute

        def tick():
            if task.state == STATE_CANCELLED:
                return False  # stop timer
            if task.state == STATE_PAUSED:
                return True   # keep timer, skip execution
            self._execute_task(task)
            # Reset state for next run if it completed
            if task.state == STATE_COMPLETED:
                task.state = STATE_RUNNING
                task.completed_at = None
            return True  # keep timer alive

        task.timer_id = GLib.timeout_add_seconds(interval, tick)
        task.state = STATE_RUNNING
        task.started_at = time.time()

        # Run first iteration immediately
        self._execute_task(task)

    def _evict_old_tasks(self):
        """Evict old completed/cancelled tasks if over limit."""
        terminal = [t for t in self._tasks.values()
                    if t.state in (STATE_COMPLETED, STATE_FAILED,
                                    STATE_CANCELLED)]
        if len(terminal) > MAX_TASK_HISTORY:
            terminal.sort(key=lambda t: t.completed_at or t.created_at)
            for t in terminal[:len(terminal) - MAX_TASK_HISTORY]:
                del self._tasks[t.task_id]

    # ── D-Bus Methods ────────────────────────────────────────

    @dbus.service.method(IFACE, in_signature='', out_signature='sst')
    def Health(self):
        """Return service health status."""
        uptime = int(time.monotonic() - self._start_time)
        active = sum(1 for t in self._tasks.values()
                     if t.state in (STATE_PENDING, STATE_RUNNING,
                                     STATE_PAUSED))
        details = '%d active, %d total, %d completed, %d failed' % (
            active, len(self._tasks),
            self._stats['tasks_completed'],
            self._stats['tasks_failed'])
        return ('healthy', details, uptime)

    @dbus.service.method(IFACE, in_signature='sss', out_signature='s')
    def CreateTask(self, name, task_type, config_json):
        """Create and start a new task.

        Args:
            name: human-readable task name
            task_type: "oneshot", "scheduled", or "agent"
            config_json: JSON config with type-specific options:
                agent: {prompt, session_id?, max_retries?}
                oneshot: {command, max_retries?}
                scheduled: {prompt|command, interval_seconds, max_retries?}

        Returns JSON: {task_id, name, type, state}
        """
        name = str(name)
        task_type = str(task_type)

        try:
            config = json.loads(config_json) if config_json else {}
        except (json.JSONDecodeError, TypeError):
            return json.dumps({'error': 'invalid config JSON'})

        if task_type not in (TYPE_ONESHOT, TYPE_SCHEDULED, TYPE_AGENT):
            return json.dumps({
                'error': 'invalid type, use: oneshot, scheduled, agent'})

        # Enforce task limit
        active = sum(1 for t in self._tasks.values()
                     if t.state in (STATE_PENDING, STATE_RUNNING,
                                     STATE_PAUSED))
        if active >= MAX_TASKS:
            return json.dumps({'error': 'too many active tasks (max %d)' %
                               MAX_TASKS})

        task = Task(name, task_type, config)
        self._tasks[task.task_id] = task
        self._stats['tasks_created'] += 1

        self._emit_audit('task.created', {
            'task_id': task.task_id,
            'name': name,
            'type': task_type,
        })

        logger.info('created task %s (%s, type=%s)',
                     task.task_id, name, task_type)

        # Start execution
        if task_type == TYPE_SCHEDULED:
            self._schedule_task(task)
        else:
            # Run async via GLib idle to not block D-Bus
            GLib.idle_add(lambda: self._execute_task(task) or False)

        self._evict_old_tasks()
        return json.dumps(task.to_dict())

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def ListTasks(self):
        """List all tasks as JSON array."""
        tasks = [t.to_dict() for t in self._tasks.values()]
        tasks.sort(key=lambda t: t['created_at'], reverse=True)
        return json.dumps(tasks)

    @dbus.service.method(IFACE, in_signature='s', out_signature='s')
    def GetTask(self, task_id):
        """Get task details. Returns JSON or null."""
        task_id = str(task_id)
        task = self._tasks.get(task_id)
        if task:
            return json.dumps(task.to_dict())
        return json.dumps(None)

    @dbus.service.method(IFACE, in_signature='s', out_signature='b')
    def CancelTask(self, task_id):
        """Cancel a task. Returns True if found and cancelled."""
        task_id = str(task_id)
        task = self._tasks.get(task_id)
        if task is None:
            return False

        if task.state in (STATE_COMPLETED, STATE_FAILED, STATE_CANCELLED):
            return False

        old_state = task.state
        task.state = STATE_CANCELLED
        task.completed_at = time.time()
        self._stats['tasks_cancelled'] += 1

        # Remove scheduled timer if any
        if task.timer_id is not None:
            GLib.source_remove(task.timer_id)
            task.timer_id = None

        self._emit_audit('task.cancelled', {
            'task_id': task.task_id,
            'name': task.name,
            'previous_state': old_state,
        })

        logger.info('cancelled task %s (%s)', task.task_id, task.name)
        return True

    @dbus.service.method(IFACE, in_signature='s', out_signature='b')
    def PauseTask(self, task_id):
        """Pause a running task. Only for scheduled tasks."""
        task_id = str(task_id)
        task = self._tasks.get(task_id)
        if task is None or task.state != STATE_RUNNING:
            return False
        if task.task_type != TYPE_SCHEDULED:
            return False

        task.state = STATE_PAUSED
        logger.info('paused task %s (%s)', task.task_id, task.name)
        return True

    @dbus.service.method(IFACE, in_signature='s', out_signature='b')
    def ResumeTask(self, task_id):
        """Resume a paused task."""
        task_id = str(task_id)
        task = self._tasks.get(task_id)
        if task is None or task.state != STATE_PAUSED:
            return False

        task.state = STATE_RUNNING
        logger.info('resumed task %s (%s)', task.task_id, task.name)
        return True

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def GetStats(self):
        """Return task supervisor statistics as JSON."""
        stats = dict(self._stats)
        active = sum(1 for t in self._tasks.values()
                     if t.state in (STATE_PENDING, STATE_RUNNING,
                                     STATE_PAUSED))
        stats['active_tasks'] = active
        stats['total_tasks'] = len(self._tasks)
        stats['uptime_seconds'] = int(
            time.monotonic() - self._start_time)
        return json.dumps(stats)


def main():
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    logger.info('starting')
    service = TaskSupervisor(bus)
    loop = GLib.MainLoop()
    logger.info('running')
    loop.run()


if __name__ == '__main__':
    main()
