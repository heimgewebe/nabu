"""Real HA 2026.11.2 authenticated text/REST and restart regression.

Run in a disposable network-isolated container, with only read-only source
and a private temporary directory. Never mount the live HA config.
Native HA conversation engine, not Ollama or physical audio.
"""
import asyncio, json, os, shutil, tempfile, pathlib, logging, sys
from contextlib import nullcontext
import subprocess
from datetime import datetime, timezone, timedelta
from aiohttp import ClientSession, ClientTimeout
from homeassistant import bootstrap, core, loader
from homeassistant.setup import async_setup_component
from homeassistant.components.assist_pipeline.pipeline import async_get_pipelines, KEY_ASSIST_PIPELINE
from homeassistant.components import conversation
from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.const import __version__
logging.basicConfig(level=logging.WARNING)

async def main():
    with nullcontext(sys.argv[2]) as tmp:
        phase = sys.argv[1]
        p = pathlib.Path(tmp).resolve()
        assert phase in ('write', 'readback')
        assert p.name == 'config' and p.parent.name.startswith('nabu-restart-e2e-')
        assert (p.parent / 'synthetic-only').is_file() and p.is_relative_to(pathlib.Path('/tmp').resolve())
        if phase == 'write':
            (p / 'custom_components').mkdir()
            shutil.copytree(pathlib.Path(__file__).resolve().parents[1] / 'nixos/system/nabu', p / 'custom_components/nabu_web')
            (p / 'configuration.yaml').write_text('{}\n')
        hass = core.HomeAssistant(tmp)
        loader.async_setup(hass)
        hass.config.skip_pip = True
        config = {'homeassistant': {'name': 'Synthetic NABU test', 'latitude': 0, 'longitude': 0, 'elevation': 0, 'unit_system': 'metric', 'time_zone': 'Europe/Berlin', 'country': 'DE', 'language': 'en'}, 'http': {'server_host': '127.0.0.1', 'server_port': 18123}, 'api': {}, 'websocket_api': {}, 'conversation': {}, 'assist_pipeline': {}}
        print('phase bootstrap', flush=True)
        try:
            assert await bootstrap.async_from_config_dict(config, hass) is not None, 'HA bootstrap'
            print('phase users', flush=True)
            if phase == 'write':
                a = await hass.auth.async_create_user('Synthetic A', group_ids=[GROUP_ID_ADMIN])
                b = await hass.auth.async_create_user('Synthetic B', group_ids=[GROUP_ID_ADMIN])
            else:
                users = {u.name: u for u in await hass.auth.async_get_users()}
                a, b = (users['Synthetic A'], users['Synthetic B'])
            tokens = []
            for user in [a, b]:
                refresh = await hass.auth.async_create_refresh_token(user, client_id='http://127.0.0.1:18123/')
                tokens.append(hass.auth.async_create_access_token(refresh))
            print('phase pipelines', flush=True)
            pipes = async_get_pipelines(hass)
            assert pipes, 'no pipeline'
            pipe = pipes[0]
            print('pipeline engine', pipe.conversation_engine, flush=True)
            private_name = 'Synthetic isolated private mode'
            private_engine = 'conversation.nabu_private_memory'
            if phase == 'write':
                data = pipe.to_json()
                data.pop('id')
                data.update(name=private_name, conversation_engine=private_engine, prefer_local_intents=False)
                private_pipe = await hass.data[KEY_ASSIST_PIPELINE].pipeline_store.async_create_item(data)
            else:
                private_pipe = next(x for x in pipes if x.name == private_name)
                pipe = next(x for x in pipes if x.id != private_pipe.id)
            assert private_pipe.conversation_engine == private_engine
            assert await async_setup_component(hass, 'nabu_web', {'nabu_web': {'memory': {'owners': [a.id], 'pipelines': [pipe.id, private_pipe.id], 'private_pipelines': [private_pipe.id], 'native_briefings': True, 'semantic_memory': True}}})
            assert conversation.async_get_agent(hass, private_engine) is not None
            # A matching real HA sentence trigger must never run for the private pipeline.
            trigger_calls = []
            async def trigger(*args, **kwargs):
                trigger_calls.append(True)
                return 'TRIGGER-EXECUTED'
            conversation.get_agent_manager(hass).register_trigger(['SYNTHETIC TRIGGER'], trigger)
            await hass.async_start()
            await hass.async_block_till_done()
            print('phase authenticated client', flush=True)
            base = 'http://127.0.0.1:18123'
            async with ClientSession(timeout=ClientTimeout(total=35), trust_env=False) as session:

                async def run(token, query, selected=None):
                    async with session.ws_connect(base + '/api/websocket') as ws:
                        assert (await ws.receive_json())['type'] == 'auth_required'
                        await ws.send_json({'type': 'auth', 'access_token': token})
                        assert (await ws.receive_json())['type'] == 'auth_ok'
                        await ws.send_json({'id': 1, 'type': 'assist_pipeline/run', 'start_stage': 'intent', 'end_stage': 'intent', 'pipeline': (selected or pipe).id, 'input': {'text': query}, 'timeout': 15})
                        events = []
                        for _ in range(25):
                            m = await asyncio.wait_for(ws.receive_json(), 20)
                            if m.get('type') == 'result' and (not m.get('success')):
                                raise AssertionError('pipeline result error ' + str(m.get('error', {}).get('code')))
                            if m.get('type') == 'event':
                                ev = m['event']
                                events.append(ev)
                                if ev.get('type') == 'error':
                                    raise AssertionError('pipeline event error ' + str(ev.get('data', {}).get('code')))
                                if ev.get('type') == 'run-end':
                                    break
                        assert events[-1]['type'] == 'run-end'
                        intent = next((e['data'] for e in events if e['type'] == 'intent-end'))
                        return intent

                async def denied_stage(start, end, data):
                    # No audio chunks are sent. The private guard must reject
                    # the run before HA requests a stream or prepares a provider.
                    async with session.ws_connect(base + '/api/websocket') as ws:
                        assert (await ws.receive_json())['type'] == 'auth_required'
                        await ws.send_json({'type': 'auth', 'access_token': tokens[0]})
                        assert (await ws.receive_json())['type'] == 'auth_ok'
                        await ws.send_json({'id': 1, 'type': 'assist_pipeline/run',
                                            'start_stage': start, 'end_stage': end,
                                            'pipeline': private_pipe.id, 'input': data, 'timeout': 15})
                        msg = await ws.receive_json()
                        assert msg.get('type') == 'result' and msg.get('success') is False, msg
                        assert 'NABU private pipeline configuration not permitted' in msg.get('error', {}).get('message', ''), msg

                def headers(token):
                    return {'Authorization': 'Bearer ' + token}
                # One fixed window for both phases, independent of how long
                # shutdown and the second bootstrap take.
                window_path = p.parent / 'history-window.json'
                if phase == 'write':
                    now = datetime.now(timezone.utc)
                    payload = {'start': (now - timedelta(minutes=1)).isoformat(),
                               'end': (now + timedelta(minutes=5)).isoformat()}
                    window_path.write_text(json.dumps(payload))
                else:
                    payload = json.loads(window_path.read_text())

                async def service(token, name, data):
                    async with session.post(base + '/api/services/nabu_web/' + name + '?return_response', headers=headers(token), json=data) as resp:
                        status = resp.status
                        if status != 200:
                            return (status, None)
                        return (status, (await resp.json()).get('service_response'))
                async def denied_service(name, data):
                    # REST's HA service adapter can report HomeAssistantError as
                    # HTTP 500. The authenticated WebSocket service interface
                    # exposes the domain error, unlike a generic server failure.
                    async with session.ws_connect(base + '/api/websocket') as ws:
                        assert (await ws.receive_json())['type'] == 'auth_required'
                        await ws.send_json({'type': 'auth', 'access_token': tokens[1]})
                        assert (await ws.receive_json())['type'] == 'auth_ok'
                        await ws.send_json({'id': 1, 'type': 'call_service',
                                            'domain': 'nabu_web', 'service': name,
                                            'service_data': data, 'return_response': True})
                        result = await ws.receive_json()
                        assert result['type'] == 'result' and result['id'] == 1
                        assert result['success'] is False
                        assert result['error']['code'] == 'home_assistant_error', result['error']['code']
                        assert result['error']['message'] == 'NABU memory: authenticated, enabled owner required'
                    status, response = await service(tokens[1], name, data)
                    assert status == 500 and response is None, status

                async def assert_unchanged(expected):
                    # HA tracks the async capture tasks and their executor jobs.
                    # Drain them before checking absence of extra writes.
                    await hass.async_block_till_done()
                    status, result = await service(tokens[0], 'conversation_history', payload)
                    assert status == 200 and result['turns'] == [expected]

                async def say(token, phrase, selected=private_pipe):
                    result = await run(token, phrase, selected)
                    return result['intent_output']['response']['speech']['plain']['speech']

                async def personal():
                    status, result = await service(tokens[0], 'personal_memory_search', {})
                    assert status == 200 and result['private_recall_active'] is True
                    return result['memories']

                async def assert_personal(expected):
                    await hass.async_block_till_done()
                    assert await personal() == expected

                query = 'What time is it?'
                if phase == 'readback':
                    status, h = await service(tokens[0], 'conversation_history', payload)
                    assert status == 200 and h['capture_active'] is True and (len(h['turns']) == 1)
                    row = h['turns'][0]
                    assert row['input_text'] == query and row['response_text'] and (row['status'] == 'completed')
                    recall = await run(tokens[0], 'Briefe mich über die letzten beiden Tage')
                    assert query in recall['intent_output']['response']['speech']['plain']['speech']
                    await assert_unchanged(row)
                    await denied_service('conversation_history', payload)
                    await assert_unchanged(row)
                    await denied_service('delete_conversation_turn', {'turn_id': row['turn_id']})
                    await assert_unchanged(row)
                    # Verify that the range restriction itself remains effective.
                    outside = {'start': payload['end'],
                               'end': (datetime.fromisoformat(payload['end']) + timedelta(minutes=1)).isoformat()}
                    status, excluded = await service(tokens[0], 'conversation_history', outside)
                    assert status == 200 and excluded['turns'] == []
                    remembered = await personal()
                    assert len(remembered) == 1
                    item = remembered[0]
                    assert item['topic'] == 'Lernen' and item['value'] == 'Beispiele helfen.'
                    assert item['provenance'] == 'owner_assertion'
                    assert item['value'] not in await say(tokens[0], 'Was weißt du privat über Lernen?', pipe)
                    assert item['value'] in await say(tokens[0], 'Was weißt du privat über Lernen?')
                    assert 'Privater Modus' in await say(tokens[0], 'SYNTHETIC TRIGGER')
                    assert not trigger_calls
                    await denied_service('personal_memory_search', {})
                    await assert_personal(remembered)
                    await denied_service('personal_memory_delete', {'topic': item['topic'], 'expected_version': item['version']})
                    await assert_personal(remembered)
                    status, removed = await service(tokens[0], 'personal_memory_delete', {'topic': item['topic'], 'expected_version': item['version']})
                    assert status == 200 and removed['deleted'] is True
                    assert await personal() == []
                    assert item['value'] not in await say(tokens[0], 'Was weißt du privat über Lernen?')
                    await assert_unchanged(row)
                    print('PASS personal memory persists and is deletable after independent restart', flush=True)
                    status, deleted = await service(tokens[0], 'delete_conversation_turn', {'turn_id': row['turn_id']})
                    assert status == 200 and deleted['deleted'] is True
                    status, empty = await service(tokens[0], 'conversation_history', payload)
                    assert status == 200 and not empty['turns']
                    print(json.dumps({'status': 'PASS', 'ha_version': __version__, 'independent_process_restart': 'pass', 'persistent_authenticated_history': 'pass', 'private_recall_after_restart': 'pass', 'cross_account_after_restart': 'pass', 'owner_delete_after_restart': 'pass', 'synthetic_only': True}), flush=True)
                    return
                intent = await run(tokens[0], query)
                speech = intent['intent_output']['response']['speech']['plain']['speech']
                assert speech, 'empty native answer'
                for _ in range(20):
                    status, h = await service(tokens[0], 'conversation_history', payload)
                    assert status == 200 and h is not None
                    if len(h['turns']) == 1:
                        break
                    await asyncio.sleep(0.2)
                assert h['capture_active'] is True and len(h['turns']) == 1
                row = h['turns'][0]
                assert row['input_text'] == query and row['response_text'] == speech and (row['status'] == 'completed')
                print('PASS real authenticated native intent and correlated persistence', flush=True)
                await denied_service('conversation_history', payload)
                await assert_unchanged(row)
                status, brief = await service(tokens[0], 'conversation_briefing', {'days': 2})
                assert status == 200 and brief['total_turns'] == 1 and brief['private_recall_active']
                phrase = 'Briefe mich über die letzten beiden Tage'
                recalled = await run(tokens[0], phrase)
                recalled_speech = recalled['intent_output']['response']['speech']['plain']['speech']
                assert query in recalled_speech
                await assert_unchanged(row)
                denied = await run(tokens[1], phrase)
                denied_speech = denied['intent_output']['response']['speech']['plain']['speech']
                assert query not in denied_speech and speech not in denied_speech
                await assert_unchanged(row)
                print('PASS real authenticated history isolation, native private recall, no recapture', flush=True)
                assert await personal() == []
                # A non-private pipeline cannot grant semantic speech access.
                assert 'Privat gespeichert' not in await say(tokens[0], 'Merke privat zu Lernen, dass FALSCH.', pipe)
                assert await personal() == []
                # Positive control: prove the synthetic HA trigger can run
                # outside the protected pipeline, using an uncaptured account.
                assert 'TRIGGER-EXECUTED' in await say(tokens[1], 'SYNTHETIC TRIGGER', pipe)
                assert len(trigger_calls) == 1
                trigger_calls.clear()
                await denied_stage('stt', 'intent', {'sample_rate': 16000})
                await denied_stage('intent', 'tts', {'text': 'SYNTHETIC ONLY'})
                await denied_stage('tts', 'tts', {'text': 'SYNTHETIC ONLY'})
                print('PASS private pipeline refuses unapproved audio stages before providers', flush=True)
                # Complete loss of private prefix must not reach an agent or trigger.
                for unknown in ('SYNTHETIC TRIGGER', 'Korridiere privat zu Obst, das FALSCH.',
                                'What time is it?', 'unerkannt'):
                    assert 'Privater Modus' in await say(tokens[0], unknown)
                    assert not trigger_calls
                    assert await personal() == []
                    await assert_unchanged(row)
                # The sentinel cannot access memories through the direct conversation API.
                async with session.post(base + '/api/conversation/process', headers=headers(tokens[0]),
                                        json={'text': 'Merke privat zu Lernen, dass FALSCH.', 'agent_id': private_engine}) as resp:
                    assert resp.status == 200
                    direct = await resp.json()
                    assert 'Privat gespeichert' not in direct['response']['speech']['plain']['speech']
                assert await personal() == []
                # Actual synthetic local ASR substitutions, not approximate topic matching.
                for malformed in ('Merke, die privat zum Thema Lernen das Bilder helfen.',
                                  'Korrigiere privat-zulern Methoden, dass Beispiele helfen.'):
                    assert 'gültigen privaten Merkeintrag' in await say(tokens[0], malformed)
                    assert await personal() == []
                    await assert_unchanged(row)
                ack = await say(tokens[0], 'Merke die privat zu Lernen, dass Bilder helfen.')
                assert 'Privat gespeichert' in ack and 'Lernen' in ack and 'Bilder helfen.' in ack
                remembered = await personal()
                assert len(remembered) == 1 and remembered[0]['value'] == 'Bilder helfen.'
                first = remembered[0]
                assert 'schon einen Eintrag' in await say(tokens[0], 'Merke dir privat zu Lernen, dass FALSCH.')
                await assert_personal(remembered)
                assert 'Privat korrigiert' in await say(tokens[0], 'Korrigiere privat zum Thema Lernen, das Beispiele helfen.')
                corrected = await personal()
                assert len(corrected) == 1 and corrected[0]['value'] == 'Beispiele helfen.'
                assert corrected[0]['version'] != first['version']
                status, conflict = await service(tokens[0], 'personal_memory_put', {'topic': 'Lernen', 'value': 'FALSCH', 'kind': 'note', 'expected_version': first['version']})
                assert status == 200 and conflict['saved'] is False
                await assert_personal(corrected)
                assert corrected[0]['value'] in await say(tokens[0], 'Was weißt du privat über Lernen?')
                assert corrected[0]['value'] not in await say(tokens[1], 'Was weißt du privat über Lernen?')
                assert 'Privat gespeichert' not in await say(tokens[1], 'Merke dir privat zu Lernen, dass FALSCH.')
                await denied_service('personal_memory_put', {'topic': 'Lernen', 'value': 'FALSCH', 'kind': 'note', 'expected_version': corrected[0]['version']})
                await assert_personal(corrected)
                await assert_unchanged(row)
                print('PASS private remember, conflict protection, correction, recall and foreign denial', flush=True)
                print('PASS phase write; preserve synthetic row for independent restart', flush=True)
        finally:
            await hass.async_stop(force=True)

def run_isolated_restart():
    assert __debug__, 'regression assertions must be enabled'
    with tempfile.TemporaryDirectory(prefix='nabu-restart-e2e-', dir='/tmp') as tmp:
        p = pathlib.Path(tmp)
        (p / 'synthetic-only').touch(mode=384)
        root = p / 'config'
        root.mkdir(mode=448)
        for phase in ('write', 'readback'):
            print('PROCESS PHASE', phase, flush=True)
            subprocess.run([sys.executable, '-B', str(pathlib.Path(__file__).resolve()), phase, str(root)], check=True, timeout=100)
        print('PASS two distinct HA processes, one private synthetic store', flush=True)
if __name__ == '__main__':
    if len(sys.argv) == 1:
        run_isolated_restart()
    elif len(sys.argv) == 3:
        asyncio.run(main())
    else:
        raise SystemExit('invalid synthetic test invocation')
