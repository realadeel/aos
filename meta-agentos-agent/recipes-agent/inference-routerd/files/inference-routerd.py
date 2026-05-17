#!/usr/bin/env python3
"""AgentOS Inference Fabric Router.

Routes inference requests (LLM, ASR, TTS) to local or cloud backends
based on policy, device state, and availability.

Cloud backend: Anthropic Messages API (Claude).
Local backend: via model-managerd inventory (when models installed).

Routing decision factors (from spec §8.2):
  Hard: policy allows cloud? network available? local model installed?
  Soft: CPU load, thermal, battery, request size

Circuit breaker: 5 cloud failures in 60s → 120s cooldown.

Config: /etc/agentos/inference.conf (JSON)
"""

import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib
import json
import os
import subprocess
import tempfile
import threading
import time
import logging
import uuid

logging.basicConfig(level=logging.INFO, format='%(name)s: %(message)s')
logger = logging.getLogger('inference-routerd')

# Routing thresholds
CPU_THRESHOLD = 80.0       # prefer cloud if CPU > 80%
THERMAL_THRESHOLD_C = 75.0  # prefer cloud if temp > 75°C
BATTERY_THRESHOLD = 20     # prefer cloud if battery < 20%
RAM_MIN_MB = 256           # prefer cloud if available RAM < 256MB

# Circuit breaker settings
CB_FAILURE_THRESHOLD = 5
CB_FAILURE_WINDOW_S = 60
CB_COOLDOWN_S = 120

# Config file path
CONFIG_FILE = '/etc/agentos/inference.conf'
TTS_OUTPUT_DIR = '/run/agentos/tts'

# Default config
DEFAULT_CONFIG = {
    'cloud': {
        'provider': 'anthropic',
        'api_key': '',
        'model': 'claude-haiku-4-5-20251001',
        'endpoint': 'https://api.anthropic.com/v1/messages',
        'max_tokens': 1024,
        'api_version': '2023-06-01',
    },
    'routing': {
        'prefer_local': True,
        'cloud_timeout': 30,
    },
    'cost': {
        'currency': 'USD',
        'input_per_million_tokens': None,
        'output_per_million_tokens': None,
    },
}


def load_config(path=CONFIG_FILE):
    """Load inference config from disk, merging with defaults."""
    config = {
        'cloud': dict(DEFAULT_CONFIG['cloud']),
        'routing': dict(DEFAULT_CONFIG['routing']),
        'cost': dict(DEFAULT_CONFIG['cost']),
    }
    if os.path.exists(path):
        try:
            with open(path, 'r') as f:
                user_conf = json.load(f)
            if 'cloud' in user_conf:
                config['cloud'].update(user_conf['cloud'])
            if 'routing' in user_conf:
                config['routing'].update(user_conf['routing'])
            if 'cost' in user_conf:
                config['cost'].update(user_conf['cost'])
            logger.info('loaded config from %s', path)
        except Exception as e:
            logger.error('failed to load config %s: %s', path, e)
    else:
        logger.warning('no config at %s, cloud inference disabled', path)
    return config


class CircuitBreaker:
    """Circuit breaker for cloud inference failures."""

    def __init__(self):
        self.failures = []
        self.open_until = 0
        self._was_open = False

    @property
    def is_open(self):
        """True if the circuit breaker is open (cloud blocked)."""
        now = time.monotonic()
        if now < self.open_until:
            return True
        if self.open_until > 0:
            self.open_until = 0
            self._was_open = True  # flag for close event
            logger.info('circuit breaker closed')
        return False

    def check_just_closed(self):
        """Check and clear the just-closed flag. Returns True once."""
        if self._was_open:
            self._was_open = False
            return True
        return False

    def record_failure(self):
        """Record a cloud failure. Opens breaker if threshold exceeded."""
        now = time.monotonic()
        self.failures.append(now)
        cutoff = now - CB_FAILURE_WINDOW_S
        self.failures = [t for t in self.failures if t > cutoff]

        if len(self.failures) >= CB_FAILURE_THRESHOLD:
            self.open_until = now + CB_COOLDOWN_S
            self.failures = []
            logger.warning('circuit breaker OPEN for %ds', CB_COOLDOWN_S)
            return True
        return False

    def record_success(self):
        """Record a successful cloud request."""
        self.failures = []


class InferenceRouterService(dbus.service.Object):
    """D-Bus service for inference routing."""

    IFACE = 'org.agentos.InferenceRouterd'

    def __init__(self, bus, proxy_factory=None):
        self._start_time = time.monotonic()
        self._bus = bus
        self._proxy_factory = proxy_factory
        self._bus_name = dbus.service.BusName(self.IFACE, bus)
        super().__init__(self._bus_name, '/org/agentos/InferenceRouterd')

        self._circuit_breaker = CircuitBreaker()
        self._config = load_config()

        self._stats = {
            'total_requests': 0,
            'local_routes': 0,
            'cloud_routes': 0,
            'failures': 0,
            'cloud_tokens_used': 0,
            'cloud_input_tokens': 0,
            'cloud_output_tokens': 0,
            'cloud_estimated_cost_usd': 0.0,
            'policy_denials': 0,
        }

        cloud_cfg = self._config.get('cloud', {})
        has_key = bool(cloud_cfg.get('api_key'))
        logger.info('registered on D-Bus (cloud: %s, key: %s)',
                     cloud_cfg.get('provider', 'none'),
                     'configured' if has_key else 'NOT SET')

    def _get_proxy(self, bus_name, obj_path):
        """Get a D-Bus proxy."""
        if self._proxy_factory:
            return self._proxy_factory(bus_name, obj_path)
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
                event['source'] = 'inference-routerd'
                iface.LogEvent(json.dumps(event))
        except Exception:
            pass

    def _call_policy(self, capability, metadata):
        """Evaluate an inference capability against policy-engine."""
        try:
            proxy = self._get_proxy('org.agentos.PolicyEngine',
                                    '/org/agentos/PolicyEngine')
            if proxy is None:
                return {
                    'action': 'deny',
                    'rule_name': '__policy_unavailable__',
                    'constraints': {},
                    'reason': 'policy-engine unreachable, deny-all',
                }
            iface = dbus.Interface(proxy, 'org.agentos.PolicyEngine')
            result_json = iface.Evaluate(
                'agent:default', capability, json.dumps(metadata))
            return json.loads(str(result_json))
        except Exception as e:
            logger.error('policy evaluation failed: %s', e)
            return {
                'action': 'deny',
                'rule_name': '__policy_error__',
                'constraints': {},
                'reason': 'policy evaluation error: %s' % e,
            }

    def _policy_metadata(self, request_id, request_type, backend, opts,
                         metrics, reason_codes):
        """Build policy metadata for an inference route decision."""
        network_state = 'wifi' if metrics.get('network_up', True) else 'down'
        return {
            'request_id': request_id,
            'request_type': request_type,
            'backend': backend,
            'purpose': opts.get('purpose', 'agent inference'),
            'privacy_class': opts.get('privacy_class', 'private'),
            'route_reasons': reason_codes,
            'device': {
                'network': network_state,
                'battery': metrics.get('battery_percent', 100),
                'cpu_percent': metrics.get('cpu_percent', 0),
                'thermal_max_c': metrics.get('thermal_max_c', 0),
                'available_ram_mb': metrics.get('available_ram_mb', 0),
            },
        }

    def _authorize_backend(self, request_id, request_type, backend, opts,
                           metrics, reason_codes):
        """Return policy result for using a backend."""
        capability = 'inference.%s' % backend
        metadata = self._policy_metadata(
            request_id, request_type, backend, opts, metrics, reason_codes)
        policy_result = self._call_policy(capability, metadata)
        self._emit_audit('inference.policy.decision', {
            'request_id': request_id,
            'capability': capability,
            'backend': backend,
            'request_type': request_type,
            'action': policy_result.get('action', 'deny'),
            'rule_name': policy_result.get('rule_name', ''),
            'reason': policy_result.get('reason', ''),
        })
        return policy_result

    def _estimate_cloud_cost(self, usage):
        """Estimate cloud cost from configured per-million token rates."""
        usage = usage or {}
        cost_cfg = self._config.get('cost', {})
        currency = cost_cfg.get('currency', 'USD')
        input_rate = cost_cfg.get('input_per_million_tokens')
        output_rate = cost_cfg.get('output_per_million_tokens')
        input_tokens = int(usage.get('input_tokens', 0) or 0)
        output_tokens = int(usage.get('output_tokens', 0) or 0)

        configured = input_rate is not None and output_rate is not None
        estimated = None
        if configured:
            estimated = (
                (input_tokens / 1000000.0) * float(input_rate)
                + (output_tokens / 1000000.0) * float(output_rate)
            )

        return {
            'currency': currency,
            'estimated': estimated,
            'pricing_configured': configured,
            'input_tokens': input_tokens,
            'output_tokens': output_tokens,
        }

    def _decorate_result(self, result, request_id, request_type, backend,
                         reason_codes, policy_result):
        """Attach observable routing, policy, usage, and cost metadata."""
        usage = result.get('usage', {}) if isinstance(result, dict) else {}
        cost = None
        if backend == 'cloud':
            cost = self._estimate_cloud_cost(usage)
            self._stats['cloud_input_tokens'] += cost['input_tokens']
            self._stats['cloud_output_tokens'] += cost['output_tokens']
            if cost['estimated'] is not None:
                self._stats['cloud_estimated_cost_usd'] += cost['estimated']

        trace = {
            'request_id': request_id,
            'request_type': request_type,
            'backend': backend,
            'model': result.get('model', ''),
            'status': result.get('status', ''),
            'latency_ms': result.get('latency_ms', 0),
            'route_decision': {
                'backend': backend,
                'reason_codes': reason_codes,
            },
            'policy_decision': {
                'action': policy_result.get('action', ''),
                'rule_name': policy_result.get('rule_name', ''),
                'reason': policy_result.get('reason', ''),
            },
            'usage': usage,
            'cost': cost,
        }

        result['request_id'] = request_id
        result['route_decision'] = trace['route_decision']
        result['policy_decision'] = trace['policy_decision']
        result['trace'] = trace
        if cost is not None:
            result['cost'] = cost
        return result

    # ── System metrics ────────────────────────────────────────

    def _get_sys_metrics(self):
        """Query sys-monitord for current device state."""
        try:
            proxy = self._get_proxy('org.agentos.SysMonitord',
                                    '/org/agentos/SysMonitord')
            if proxy is None:
                return self._conservative_defaults()

            iface = dbus.Interface(proxy, 'org.agentos.SysMonitord')
            cpu = json.loads(str(iface.GetCpu()))
            memory = json.loads(str(iface.GetMemory()))
            thermal = json.loads(str(iface.GetThermal()))
            network = json.loads(str(iface.GetNetwork()))

            max_temp = 0.0
            for zone in thermal:
                temp = zone.get('temp_c', 0)
                if temp > max_temp:
                    max_temp = temp

            return {
                'cpu_percent': cpu.get('cpu', 0),
                'thermal_max_c': max_temp,
                'available_ram_mb': memory.get('available_mb', 0),
                'battery_percent': 100,  # Pi 5 has no battery
                'network_up': network.get('network_up', True),
            }
        except Exception as e:
            logger.error('sys-monitord query failed: %s', e)
            return self._conservative_defaults()

    def _conservative_defaults(self):
        """Conservative defaults when sys-monitord is unavailable."""
        return {
            'cpu_percent': 90.0,
            'thermal_max_c': 80.0,
            'available_ram_mb': 128,
            'battery_percent': 10,
            'network_up': True,  # assume up, let net-brokerd fail if not
        }

    # ── Model manager queries ─────────────────────────────────

    def _check_local_model(self, capability):
        """Query model-managerd for whether a local model exists."""
        try:
            proxy = self._get_proxy('org.agentos.ModelManagerd',
                                    '/org/agentos/ModelManagerd')
            if proxy is None:
                return False
            iface = dbus.Interface(proxy, 'org.agentos.ModelManagerd')
            return bool(iface.HasCapability(capability))
        except Exception as e:
            logger.debug('model-managerd query failed: %s', e)
            return False

    def _get_best_local_model(self, capability):
        """Get the best local model info for a capability."""
        try:
            proxy = self._get_proxy('org.agentos.ModelManagerd',
                                    '/org/agentos/ModelManagerd')
            if proxy is None:
                return None
            iface = dbus.Interface(proxy, 'org.agentos.ModelManagerd')
            result = json.loads(str(iface.GetBestModel(capability)))
            return result
        except Exception:
            return None

    # ── Routing ───────────────────────────────────────────────

    def _decide_route(self, request_type, opts):
        """Decide whether to route locally or to cloud.

        Returns (backend, reason_codes) where backend is 'local' or 'cloud'.
        """
        metrics = self._get_sys_metrics()
        reasons = []

        # Hard constraint: check model-managerd for local model
        has_local_model = self._check_local_model(request_type)

        # Hard constraint: cloud API key configured?
        cloud_cfg = self._config.get('cloud', {})
        has_cloud_key = bool(cloud_cfg.get('api_key'))

        # Hard constraint: network needed for cloud
        network_up = metrics.get('network_up', True)

        # Circuit breaker check — also emit close event if it just closed
        if not self._circuit_breaker.is_open:
            if self._circuit_breaker.check_just_closed():
                self._emit_audit('inference.circuit_breaker.close', {
                    'backend': 'cloud',
                })
        else:
            reasons.append('circuit_breaker_open')
            if has_local_model:
                return 'local', reasons
            else:
                return 'cloud', reasons + ['no_local_model', 'forced']

        # Soft constraints — prefer cloud when device stressed
        prefer_cloud = False
        if metrics['cpu_percent'] > CPU_THRESHOLD:
            prefer_cloud = True
            reasons.append('cpu_high')
        if metrics['thermal_max_c'] > THERMAL_THRESHOLD_C:
            prefer_cloud = True
            reasons.append('thermal_high')
        if metrics['available_ram_mb'] < RAM_MIN_MB:
            prefer_cloud = True
            reasons.append('ram_low')
        if metrics['battery_percent'] < BATTERY_THRESHOLD:
            prefer_cloud = True
            reasons.append('battery_low')

        # Decision
        if has_local_model and not prefer_cloud:
            return 'local', reasons + ['local_model_available']
        elif has_cloud_key and network_up:
            return 'cloud', reasons + ['cloud_selected']
        elif has_local_model:
            return 'local', reasons + ['no_cloud_fallback_local']
        elif not has_cloud_key:
            return 'cloud', reasons + ['no_local_model', 'no_api_key']
        else:
            return 'cloud', reasons + ['no_local_model', 'no_network']

    # ── Cloud inference (Anthropic Messages API) ─────────────

    def _do_cloud_inference(self, request_type, prompt, opts):
        """Execute cloud inference via net-brokerd → Anthropic Messages API.

        Constructs a proper Anthropic API request, sends it through
        net-brokerd's HttpRequest method, parses the response.
        """
        cloud_cfg = self._config.get('cloud', {})
        api_key = cloud_cfg.get('api_key', '')
        model = opts.get('model',
                         cloud_cfg.get('model', 'claude-haiku-4-5-20251001'))
        endpoint = cloud_cfg.get('endpoint',
                                  'https://api.anthropic.com/v1/messages')
        max_tokens = opts.get('max_tokens',
                              cloud_cfg.get('max_tokens', 1024))
        api_version = cloud_cfg.get('api_version', '2023-06-01')

        if not api_key:
            return {
                'backend': 'cloud',
                'status': 'error',
                'error': 'no API key configured',
                'response': '',
                'note': 'Set cloud.api_key in /etc/agentos/inference.conf',
            }

        # Build Anthropic Messages API request body
        if request_type == 'llm':
            system_text = opts.get('system', '')
            messages = opts.get('messages', [])
            if not messages:
                messages = [{'role': 'user', 'content': prompt}]
            request_body = {
                'model': model,
                'max_tokens': max_tokens,
                'messages': messages,
            }
            if system_text:
                request_body['system'] = system_text
        else:
            # ASR/TTS/embed: wrap as LLM request (future: dedicated endpoints)
            request_body = {
                'model': model,
                'max_tokens': max_tokens,
                'messages': [{'role': 'user', 'content': prompt}],
            }

        headers = {
            'x-api-key': api_key,
            'anthropic-version': api_version,
            'content-type': 'application/json',
        }

        body_json = json.dumps(request_body)

        # Send via net-brokerd
        start_time = time.monotonic()
        try:
            proxy = self._get_proxy('org.agentos.NetBrokerd',
                                    '/org/agentos/NetBrokerd')
            if proxy is None:
                return {
                    'backend': 'cloud',
                    'status': 'error',
                    'error': 'net-brokerd unavailable',
                    'response': '',
                }

            iface = dbus.Interface(proxy, 'org.agentos.NetBrokerd')
            success, status_code, resp_body = iface.HttpRequest(
                'POST', endpoint, json.dumps(headers), body_json)

            elapsed_ms = int((time.monotonic() - start_time) * 1000)
            success = bool(success)
            status_code = int(status_code)
            resp_body = str(resp_body)

            if not success:
                logger.error('cloud HTTP error: %s', resp_body)
                return {
                    'backend': 'cloud',
                    'status': 'error',
                    'error': resp_body,
                    'response': '',
                    'latency_ms': elapsed_ms,
                }

            if status_code != 200:
                logger.error('cloud API error %d: %s',
                             status_code, resp_body[:200])
                return {
                    'backend': 'cloud',
                    'status': 'error',
                    'error': 'HTTP %d' % status_code,
                    'response': resp_body[:500],
                    'latency_ms': elapsed_ms,
                }

            # Parse Anthropic response
            try:
                api_resp = json.loads(resp_body)
            except json.JSONDecodeError:
                return {
                    'backend': 'cloud',
                    'status': 'error',
                    'error': 'invalid JSON in API response',
                    'response': resp_body[:500],
                    'latency_ms': elapsed_ms,
                }

            # Extract text from content blocks
            content_blocks = api_resp.get('content', [])
            text_parts = []
            for block in content_blocks:
                if block.get('type') == 'text':
                    text_parts.append(block.get('text', ''))
            response_text = '\n'.join(text_parts)

            # Track token usage
            usage = api_resp.get('usage', {})
            input_tokens = usage.get('input_tokens', 0)
            output_tokens = usage.get('output_tokens', 0)
            self._stats['cloud_tokens_used'] += input_tokens + output_tokens

            logger.info('cloud OK: %d in + %d out tokens, %dms',
                        input_tokens, output_tokens, elapsed_ms)

            return {
                'backend': 'cloud',
                'status': 'ok',
                'response': response_text,
                'model': api_resp.get('model', model),
                'usage': {
                    'input_tokens': input_tokens,
                    'output_tokens': output_tokens,
                },
                'stop_reason': api_resp.get('stop_reason', ''),
                'latency_ms': elapsed_ms,
            }

        except Exception as e:
            elapsed_ms = int((time.monotonic() - start_time) * 1000)
            logger.error('cloud inference exception: %s', e)
            return {
                'backend': 'cloud',
                'status': 'error',
                'error': str(e),
                'response': '',
                'latency_ms': elapsed_ms,
            }

    # ── Local inference ──────────────────────────────────────

    def _do_local_inference(self, request_type, prompt, opts):
        """Execute local inference using installed model.

        Queries model-managerd for the best model, dispatches to the
        appropriate backend based on model_info['backend']:
          - 'llama.cpp' → llama-cli subprocess
          - 'whisper.cpp' → whisper-cli subprocess
          - 'piper' → piper subprocess
        """
        model_info = self._get_best_local_model(request_type)
        if model_info is None:
            return {
                'backend': 'local',
                'status': 'error',
                'error': 'no local model for %s' % request_type,
                'response': '',
                'note': 'Register a model via model-managerd',
            }

        backend_type = model_info.get('backend', '')
        model_name = model_info.get('name', model_info.get('model_id', ''))

        start_time = time.monotonic()

        try:
            if request_type == 'llm' and backend_type == 'llama.cpp':
                result = self._run_llama_cpp(model_info, prompt, opts)
            elif request_type == 'asr' and backend_type == 'whisper.cpp':
                result = self._run_whisper_cpp(model_info, prompt, opts)
            elif request_type == 'tts' and backend_type == 'piper':
                result = self._run_piper(model_info, prompt, opts)
            else:
                return {
                    'backend': 'local',
                    'status': 'error',
                    'error': 'unsupported backend: %s for %s' % (
                        backend_type, request_type),
                    'response': '',
                    'model': model_name,
                }

            elapsed_ms = int((time.monotonic() - start_time) * 1000)
            result['latency_ms'] = elapsed_ms
            result['model'] = model_name
            return result

        except Exception as e:
            elapsed_ms = int((time.monotonic() - start_time) * 1000)
            logger.error('local inference error (%s/%s): %s',
                         request_type, backend_type, e)
            return {
                'backend': 'local',
                'status': 'error',
                'error': str(e),
                'response': '',
                'model': model_name,
                'latency_ms': elapsed_ms,
            }

    def _run_llama_cpp(self, model_info, prompt, opts):
        """Run llama.cpp CLI for local LLM inference."""
        model_path = model_info.get('model_path', '')
        if not model_path or not os.path.exists(model_path):
            return {
                'backend': 'local',
                'status': 'error',
                'error': 'model file not found: %s' % model_path,
                'response': '',
            }

        params = model_info.get('parameters', {})
        threads = params.get('threads', 4)
        ctx_size = params.get('context_size', 2048)
        temp = params.get('temperature', 0.7)
        top_p = params.get('top_p', 0.9)
        repeat_penalty = params.get('repeat_penalty', 1.1)
        max_tokens = min(opts.get('max_tokens', 256), 256)

        # Build llama-cli command
        cmd = [
            'llama-cli',
            '-m', model_path,
            '-p', prompt,
            '-n', str(max_tokens),
            '-t', str(threads),
            '-c', str(ctx_size),
            '--temp', str(temp),
            '--top-p', str(top_p),
            '--repeat-penalty', str(repeat_penalty),
            '--no-display-prompt',
            '--no-conversation',
        ]

        # Apply GBNF grammar constraint only when explicitly requested
        grammar = opts.get('grammar', '')
        if grammar:
            grammar_file = '/etc/agentos/grammars/%s.gbnf' % grammar
            if os.path.exists(grammar_file):
                cmd.extend(['--grammar-file', grammar_file])

        timeout = opts.get('timeout', 60)
        logger.info('llama.cpp: %s, %d tokens, grammar=%s',
                     model_path, max_tokens, grammar or 'none')

        proc = subprocess.run(
            cmd, capture_output=True, text=True,
            timeout=timeout)

        if proc.returncode != 0:
            error_msg = proc.stderr.strip()[:500] if proc.stderr else \
                'exit code %d' % proc.returncode
            return {
                'backend': 'local',
                'status': 'error',
                'error': error_msg,
                'response': '',
            }

        response = proc.stdout.strip()
        return {
            'backend': 'local',
            'status': 'ok',
            'response': response,
        }

    def _run_whisper_cpp(self, model_info, audio_path, opts):
        """Run whisper.cpp CLI for local ASR (speech-to-text).

        Args:
            model_info: model dict from model-managerd
            audio_path: path to raw PCM or WAV audio file
            opts: {language, threads, ...}
        """
        model_path = model_info.get('model_path', '')
        if not model_path or not os.path.exists(model_path):
            return {
                'backend': 'local',
                'status': 'error',
                'error': 'model file not found: %s' % model_path,
                'response': '',
            }

        if not audio_path or not os.path.exists(audio_path):
            return {
                'backend': 'local',
                'status': 'error',
                'error': 'audio file not found: %s' % audio_path,
                'response': '',
            }

        params = model_info.get('parameters', {})
        threads = opts.get('threads', params.get('threads', 4))
        language = opts.get('language', params.get('language', 'en'))

        # Convert raw PCM to WAV if needed (whisper.cpp expects WAV)
        input_file = audio_path
        tmp_wav = None
        if audio_path.endswith('.raw') or audio_path.endswith('.pcm'):
            tmp_wav = '/tmp/' + os.path.basename(audio_path) + '.wav'
            try:
                import struct as _struct
                raw_data = open(audio_path, 'rb').read()
                sample_rate = 16000
                num_channels = 1
                bits_per_sample = 16
                byte_rate = sample_rate * num_channels * bits_per_sample // 8
                block_align = num_channels * bits_per_sample // 8
                data_size = len(raw_data)
                with open(tmp_wav, 'wb') as wf:
                    wf.write(b'RIFF')
                    wf.write(_struct.pack('<I', 36 + data_size))
                    wf.write(b'WAVEfmt ')
                    wf.write(_struct.pack('<IHHIIHH', 16, 1, num_channels,
                             sample_rate, byte_rate, block_align,
                             bits_per_sample))
                    wf.write(b'data')
                    wf.write(_struct.pack('<I', data_size))
                    wf.write(raw_data)
                input_file = tmp_wav
            except Exception as e:
                logger.warning('raw->wav conversion failed: %s', e)

        # Build whisper-cli command
        cmd = [
            'whisper-cli',
            '-m', model_path,
            '-f', input_file,
            '-t', str(threads),
            '-l', language,
            '--no-timestamps',
            '--output-txt',
        ]

        logger.info('whisper.cpp: %s, lang=%s', model_path, language)

        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True,
                timeout=opts.get('timeout', 60))

            if proc.returncode != 0:
                error_msg = proc.stderr.strip()[:500] if proc.stderr else \
                    'exit code %d' % proc.returncode
                return {
                    'backend': 'local',
                    'status': 'error',
                    'error': error_msg,
                    'response': '',
                }

            transcription = proc.stdout.strip()
            return {
                'backend': 'local',
                'status': 'ok',
                'response': transcription,
            }
        finally:
            # Clean up temp wav
            if tmp_wav and os.path.exists(tmp_wav):
                try:
                    os.unlink(tmp_wav)
                except OSError:
                    pass

    def _run_piper(self, model_info, text, opts):
        """Run Piper TTS for local text-to-speech.

        Args:
            model_info: model dict from model-managerd
            text: text to synthesize
            opts: {output_path, ...}

        Returns result with 'output_path' pointing to the audio file.
        """
        model_path = model_info.get('model_path', '')
        config_path = model_info.get('config_path', '')

        if not model_path or not os.path.exists(model_path):
            return {
                'backend': 'local',
                'status': 'error',
                'error': 'model file not found: %s' % model_path,
                'response': '',
            }

        # Output file
        output_path = opts.get('output_path', '')
        if not output_path:
            fd, output_path = tempfile.mkstemp(
                suffix='.raw', prefix='tts_',
                dir=TTS_OUTPUT_DIR)
            os.close(fd)

        # Build piper command (reads text from stdin, writes audio to stdout)
        cmd = [
            'piper',
            '--model', model_path,
            '--output_raw',
        ]
        if config_path and os.path.exists(config_path):
            cmd.extend(['--config', config_path])

        logger.info('piper: %s, text=%d chars', model_path, len(text))

        proc = subprocess.run(
            cmd, input=text.encode('utf-8'), capture_output=True,
            timeout=opts.get('timeout', 60))

        if proc.returncode != 0:
            error_msg = proc.stderr.decode('utf-8', errors='replace').strip()[:500]
            return {
                'backend': 'local',
                'status': 'error',
                'error': error_msg or 'exit code %d' % proc.returncode,
                'response': '',
            }

        # Write raw audio to output file
        try:
            with open(output_path, 'wb') as f:
                f.write(proc.stdout)
        except OSError as e:
            return {
                'backend': 'local',
                'status': 'error',
                'error': 'cannot write output: %s' % e,
                'response': '',
            }

        audio_bytes = len(proc.stdout)
        duration_ms = int(audio_bytes / (16000 * 2) * 1000)  # 16kHz 16-bit mono

        return {
            'backend': 'local',
            'status': 'ok',
            'response': output_path,
            'output_path': output_path,
            'audio_bytes': audio_bytes,
            'duration_ms': duration_ms,
        }

    # ── D-Bus Methods ────────────────────────────────────────

    @dbus.service.method(IFACE, in_signature='', out_signature='sst')
    def Health(self):
        """Return service health status."""
        uptime = int(time.monotonic() - self._start_time)
        cb_state = 'open' if self._circuit_breaker.is_open else 'closed'
        cloud_cfg = self._config.get('cloud', {})
        has_key = bool(cloud_cfg.get('api_key'))
        details = ('%d reqs (L:%d C:%d F:%d), cb:%s, key:%s' % (
            self._stats['total_requests'],
            self._stats['local_routes'],
            self._stats['cloud_routes'],
            self._stats['failures'],
            cb_state,
            'yes' if has_key else 'NO'))
        return ('healthy', details, uptime)

    @dbus.service.method(IFACE, in_signature='sss', out_signature='s',
                         async_callbacks=('reply_handler', 'error_handler'))
    def Infer(self, request_type, prompt, opts_json,
              reply_handler, error_handler):
        """Submit an inference request.

        Runs asynchronously in a worker thread so subprocess.run() doesn't
        block the GLib main loop (which would cause the D-Bus daemon to
        kill the connection after 25s).

        Args:
            request_type: "llm", "asr", "tts", or "embed"
            prompt: the input text/data
            opts_json: JSON options {model, max_tokens, system, messages}
        """
        self._stats['total_requests'] += 1
        request_type = str(request_type)
        prompt = str(prompt)

        try:
            opts = json.loads(opts_json) if opts_json else {}
        except (json.JSONDecodeError, TypeError):
            opts = {}

        def _do_infer():
            try:
                request_id = str(uuid.uuid4())[:12]
                # Decide route
                backend, reason_codes = self._decide_route(request_type, opts)
                metrics = self._get_sys_metrics()

                # Emit routing audit event (spec §8.3)
                self._emit_audit('inference.route.selected', {
                    'request_id': request_id,
                    'backend': backend,
                    'request_type': request_type,
                    'reason_codes': reason_codes,
                    'sys_monitor_snapshot': {
                        'cpu': metrics['cpu_percent'],
                        'thermal': metrics['thermal_max_c'],
                        'ram_available_mb': metrics['available_ram_mb'],
                        'battery': metrics['battery_percent'],
                    },
                })

                policy_result = self._authorize_backend(
                    request_id, request_type, backend, opts, metrics,
                    reason_codes)
                if policy_result.get('action') != 'allow':
                    if backend == 'cloud' and self._check_local_model(request_type):
                        local_reasons = reason_codes + [
                            'cloud_policy_denied_try_local']
                        local_policy = self._authorize_backend(
                            request_id, request_type, 'local', opts, metrics,
                            local_reasons)
                        if local_policy.get('action') == 'allow':
                            backend = 'local'
                            reason_codes = local_reasons
                            policy_result = local_policy
                        else:
                            self._stats['policy_denials'] += 1
                            result = {
                                'backend': backend,
                                'status': 'error',
                                'error': policy_result.get(
                                    'reason', 'denied by policy'),
                                'response': '',
                            }
                            result = self._decorate_result(
                                result, request_id, request_type, backend,
                                reason_codes, policy_result)
                            GLib.idle_add(reply_handler, json.dumps(result))
                            return
                    else:
                        self._stats['policy_denials'] += 1
                        result = {
                            'backend': backend,
                            'status': 'error',
                            'error': policy_result.get(
                                'reason', 'denied by policy'),
                            'response': '',
                        }
                        result = self._decorate_result(
                            result, request_id, request_type, backend,
                            reason_codes, policy_result)
                        GLib.idle_add(reply_handler, json.dumps(result))
                        return

                # Execute — with fallback from local to cloud on failure
                if backend == 'local':
                    self._stats['local_routes'] += 1
                    result = self._do_local_inference(
                        request_type, prompt, opts)

                    # Fallback to cloud if local failed and cloud available
                    if result.get('status') == 'error':
                        cloud_cfg = self._config.get('cloud', {})
                        has_cloud_key = bool(cloud_cfg.get('api_key'))
                        if (has_cloud_key and
                                not self._circuit_breaker.is_open):
                            local_error = result.get('error', '')
                            logger.warning(
                                'local failed (%s), falling back to cloud',
                                local_error)
                            fallback_reasons = reason_codes + [
                                'local_failed_fallback_cloud']
                            cloud_policy = self._authorize_backend(
                                request_id, request_type, 'cloud', opts,
                                metrics, fallback_reasons)
                            if cloud_policy.get('action') != 'allow':
                                self._stats['policy_denials'] += 1
                                reason_codes = fallback_reasons
                                policy_result = cloud_policy
                                result['fallback_blocked_by_policy'] = True
                                result['policy_error'] = cloud_policy.get(
                                    'reason', 'denied by policy')
                                result = self._decorate_result(
                                    result, request_id, request_type, backend,
                                    reason_codes, policy_result)
                                GLib.idle_add(
                                    reply_handler, json.dumps(result))
                                return

                            self._stats['cloud_routes'] += 1
                            result = self._do_cloud_inference(
                                request_type, prompt, opts)
                            result['fallback_from'] = 'local'
                            result['local_error'] = local_error
                            backend = 'cloud'
                            reason_codes = fallback_reasons
                            policy_result = cloud_policy

                            if result.get('status') == 'error':
                                opened = (self._circuit_breaker
                                          .record_failure())
                                self._stats['failures'] += 1
                                if opened:
                                    self._emit_audit(
                                        'inference.circuit_breaker.open', {
                                            'backend': 'cloud',
                                            'failure_count':
                                                CB_FAILURE_THRESHOLD,
                                            'cooldown_seconds':
                                                CB_COOLDOWN_S,
                                        })
                            else:
                                self._circuit_breaker.record_success()
                else:
                    self._stats['cloud_routes'] += 1
                    result = self._do_cloud_inference(
                        request_type, prompt, opts)

                    if result.get('status') == 'error':
                        opened = self._circuit_breaker.record_failure()
                        self._stats['failures'] += 1
                        if opened:
                            self._emit_audit(
                                'inference.circuit_breaker.open', {
                                    'backend': 'cloud',
                                    'failure_count': CB_FAILURE_THRESHOLD,
                                    'cooldown_seconds': CB_COOLDOWN_S,
                                })
                    else:
                        self._circuit_breaker.record_success()

                result = self._decorate_result(
                    result, request_id, request_type, backend, reason_codes,
                    policy_result)

                self._emit_audit('inference.completed', {
                    'request_id': request_id,
                    'backend': backend,
                    'request_type': request_type,
                    'status': result.get('status', ''),
                    'model': result.get('model', ''),
                    'usage': result.get('usage', {}),
                    'cost': result.get('cost'),
                    'latency_ms': result.get('latency_ms', 0),
                })

                logger.info('%s -> %s (%s)',
                            request_type, backend,
                            ', '.join(reason_codes))

                GLib.idle_add(reply_handler, json.dumps(result))

            except Exception as e:
                logger.error('Infer thread error: %s', e)
                error_result = json.dumps({
                    'status': 'error',
                    'error': str(e),
                    'response': '',
                })
                GLib.idle_add(reply_handler, error_result)

        t = threading.Thread(target=_do_infer, daemon=True)
        t.start()

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def GetStats(self):
        """Return routing statistics as JSON."""
        stats = dict(self._stats)
        stats['circuit_breaker'] = (
            'open' if self._circuit_breaker.is_open else 'closed')
        stats['uptime_seconds'] = int(
            time.monotonic() - self._start_time)
        cloud_cfg = self._config.get('cloud', {})
        stats['cloud_provider'] = cloud_cfg.get('provider', 'none')
        stats['cloud_model'] = cloud_cfg.get('model', 'none')
        stats['cloud_key_set'] = bool(cloud_cfg.get('api_key'))
        return json.dumps(stats)

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def GetRoutePreview(self):
        """Preview what route would be chosen right now."""
        metrics = self._get_sys_metrics()
        backend, reasons = self._decide_route('llm', {})
        preview_id = 'preview'
        metadata = self._policy_metadata(
            preview_id, 'llm', backend, {}, metrics, reasons)
        policy = self._call_policy('inference.%s' % backend, metadata)
        return json.dumps({
            'would_route_to': backend,
            'reason_codes': reasons,
            'policy_decision': {
                'action': policy.get('action', ''),
                'rule_name': policy.get('rule_name', ''),
                'reason': policy.get('reason', ''),
            },
            'current_metrics': metrics,
            'circuit_breaker': (
                'open' if self._circuit_breaker.is_open else 'closed'),
            'cloud_configured': bool(
                self._config.get('cloud', {}).get('api_key')),
            'local_model_available': self._check_local_model('llm'),
        })

    @dbus.service.method(IFACE, in_signature='', out_signature='s')
    def ReloadConfig(self):
        """Reload inference config from disk."""
        try:
            self._config = load_config()
            cloud_cfg = self._config.get('cloud', {})
            has_key = bool(cloud_cfg.get('api_key'))
            msg = 'config reloaded (key: %s)' % (
                'set' if has_key else 'not set')
            logger.info(msg)
            return json.dumps({'success': True, 'message': msg})
        except Exception as e:
            msg = 'reload failed: %s' % e
            logger.error(msg)
            return json.dumps({'success': False, 'message': msg})


def main():
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    logger.info('starting')
    service = InferenceRouterService(bus)
    loop = GLib.MainLoop()
    logger.info('running')
    loop.run()


if __name__ == '__main__':
    main()
