"""CLI transport uses saved ChatGPT auth, scoped context and checked output."""
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from jobseeker.codex_client import CodexClient, evidence_schema
from jobseeker.config import LLMConfig, load_config
from jobseeker.pipeline import Pipeline


class CodexClientTests(unittest.TestCase):
    def client(self):
        with patch('jobseeker.codex_client.shutil.which', return_value='/fake/codex'):
            return CodexClient(LLMConfig(enabled=True, provider='codex', model='gpt-6.1-sol'))

    def test_chatgpt_login_is_available_without_api_key(self):
        c = self.client()
        with patch('jobseeker.codex_client.subprocess.run', return_value=subprocess.CompletedProcess([],0,'','Logged in using ChatGPT')) as run:
            self.assertTrue(c.available);self.assertTrue(c.available)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(c._key, '')

    def test_api_key_login_is_not_used_as_subscription(self):
        c = self.client()
        with patch('jobseeker.codex_client.subprocess.run', return_value=subprocess.CompletedProcess([],0,'Logged in using an API key','')):
            self.assertFalse(c.available)
        self.assertIn('ChatGPT',c.unavailable_reason())

    def test_api_keys_are_removed_from_child_environment(self):
        with patch.dict(os.environ,{'OPENAI_API_KEY':'private','CODEX_API_KEY':'private','OPENAI_BASE_URL':'https://other.invalid'}):
            env = CodexClient._environment()
        self.assertNotIn('OPENAI_API_KEY',env);self.assertNotIn('CODEX_API_KEY',env)
        self.assertNotIn('OPENAI_BASE_URL',env)

    def test_system_proxy_is_forwarded_only_to_child(self):
        with patch.dict(os.environ,{},clear=True), \
             patch('jobseeker.codex_client.urllib.request.getproxies',return_value={'https':'http://127.0.0.1:7897'}):
            env=CodexClient._environment()
            self.assertEqual(env['HTTPS_PROXY'],'http://127.0.0.1:7897')
            self.assertNotIn('HTTPS_PROXY',os.environ)

    def test_cli_uses_stdin_temp_context_and_json_schema(self):
        c = self.client();c._checked=True;c._ready=True
        observed = {}
        class Process:
            returncode=0
            def __init__(self,args,**kwargs):
                observed.update(args=args,kwargs=kwargs)
            def communicate(self,prompt=None,timeout=None):
                observed.update(prompt=prompt,timeout=timeout)
                args=observed['args']
                schema=Path(args[args.index('--output-schema')+1])
                self_schema=json.loads(schema.read_text())
                assert self_schema['additionalProperties'] is False
                Path(args[args.index('--output-last-message')+1]).write_text('{"score":0,"reason":"test","requirements":[]}')
                return '',''
        with patch('jobseeker.codex_client.subprocess.Popen',Process):
            result=c._call_openai('private input')
        self.assertEqual(json.loads(result)['score'],0)
        args=observed['args'];self.assertEqual(args[-1],'-')
        self.assertNotIn('private input',' '.join(args))
        self.assertIn('private input',observed['prompt'])
        self.assertIn('--ephemeral',args);self.assertIn('--ignore-user-config',args)
        self.assertIn('read-only',args);self.assertIn('shell_tool',args)
        self.assertFalse(Path(observed['kwargs']['cwd']).exists())

    def test_failure_does_not_log_private_cli_transcript(self):
        c=self.client();c._checked=True;c._ready=True
        class Process:
            returncode=1
            def __init__(self,*args,**kw):pass
            def communicate(self,*args,**kw):return 'private resume','private key'
        with patch('jobseeker.codex_client.subprocess.Popen',Process):
            with self.assertRaises(RuntimeError) as error:c._call_openai('private resume')
        self.assertNotIn('private',str(error.exception))

    def test_timeout_kills_process_group(self):
        c=self.client();c._checked=True;c._ready=True
        killed=[]
        class Process:
            pid=4321
            def __init__(self,*args,**kw):self.first=True
            def communicate(self,*args,**kw):
                if self.first:
                    self.first=False
                    raise subprocess.TimeoutExpired('codex',1)
                return '',''
            def kill(self):killed.append(True)
        with patch('jobseeker.codex_client.subprocess.Popen',Process), patch('jobseeker.codex_client.os.killpg',create=True) as kill:
            with self.assertRaises(subprocess.TimeoutExpired):c._call_openai('input')
        if os.name!='nt':kill.assert_called_once()
        else:self.assertEqual(killed,[True])

    def test_reasoning_change_invalidates_cache(self):
        c=self.client();before=c.cache_context
        c.cfg.codex_reasoning_effort='medium'
        self.assertNotEqual(c.cache_context,before)

    def test_pipeline_selects_codex_provider(self):
        cfg=load_config();cfg.llm.provider='codex';cfg.llm.enabled=True
        with patch('jobseeker.codex_client.shutil.which',return_value='/fake/codex'), \
             patch.object(CodexClient,'_check_login'):
            client,cache=Pipeline(cfg)._build_llm()
        self.assertIsInstance(client,CodexClient);self.assertIsNotNone(cache)
