"""Small Chromium CDP driver for offline picker checks. No browser package required.

Linux development checks only: Chromium's debugging pipe is passed through bash.
All navigation is to the test stub or an explicitly supplied local library server.
"""
import base64
import errno
import json
import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import tempfile
import time

CHROMIUM = shutil.which('chromium-browser') or shutil.which('chromium')


class Browser:
    def __init__(self, width=1440, height=1100):
        assert CHROMIUM is not None
        self.profile = tempfile.TemporaryDirectory(prefix='picker-chromium-')
        self.process = subprocess.Popen(
            ['bash', '-c', 'exec 3<&0 4>&1; exec "$@"', '--', CHROMIUM,
             '--headless=new', '--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage',
             '--disable-background-networking', '--no-first-run', '--no-default-browser-check',
             '--host-resolver-rules=MAP lastbook.invalid 127.0.0.1', '--no-proxy-server',
             '--remote-debugging-pipe', '--user-data-dir=' + self.profile.name, 'about:blank'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            start_new_session=True)
        assert self.process.stdin is not None and self.process.stdout is not None
        self.buffer = b''
        self.serial = 0
        self.session = None
        target = self.call('Target.createTarget', {'url': 'about:blank'})['targetId']
        self.session = self.call('Target.attachToTarget', {'targetId': target, 'flatten': True})['sessionId']
        self.call('Page.enable')
        self.call('Runtime.enable')
        self.call('Emulation.setDeviceMetricsOverride', {'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': False})

    def call(self, method, params=None):
        self.serial += 1
        request = {'id': self.serial, 'method': method, 'params': params or {}}
        if self.session:
            request['sessionId'] = self.session
        self.process.stdin.write(json.dumps(request).encode('utf-8') + b'\0')
        self.process.stdin.flush()
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            if b'\0' not in self.buffer:
                if not select.select([self.process.stdout], [], [], 1)[0]:
                    continue
                chunk = os.read(self.process.stdout.fileno(), 65536)
                if not chunk:
                    raise RuntimeError('Chromium closed its debugging pipe')
                self.buffer += chunk
            while b'\0' in self.buffer:
                message, self.buffer = self.buffer.split(b'\0', 1)
                reply = json.loads(message)
                if reply.get('id') == self.serial:
                    if 'error' in reply:
                        raise RuntimeError(reply['error'])
                    return reply.get('result', {})
        raise TimeoutError(method)

    def js(self, expression):
        result = self.call('Runtime.evaluate', {'expression': expression, 'returnByValue': True, 'awaitPromise': True})
        if result.get('exceptionDetails'):
            raise AssertionError(result['exceptionDetails'])
        return result.get('result', {}).get('value')

    def wait(self, expression, timeout=12):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.js(expression):
                return
            time.sleep(.05)
        raise AssertionError('Timed out: ' + expression + '\n' + str(self.js('document.body.innerText')))

    def open(self, url):
        self.call('Page.navigate', {'url': 'about:blank'})
        self.wait("location.href === 'about:blank'")
        self.call('Page.navigate', {'url': url})
        self.wait("document.readyState === 'complete'")

    def click(self, selector):
        self.js(f'document.querySelector({json.dumps(selector)}).click()')

    def screenshot(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        image = self.call('Page.captureScreenshot', {'format': 'png', 'captureBeyondViewport': False})
        Path(path).write_bytes(base64.b64decode(image['data']))

    def close(self):
        # Chromium's children can outlive the main process and keep writing Default.
        # The launcher owns this session, so never signal the test runner's group.
        try:
            os.killpg(self.process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        finally:
            # Kill remaining children even when the main process exited promptly.
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.process.wait(timeout=5)
            assert self.process.stdin is not None and self.process.stdout is not None
            self.process.stdin.close()
            self.process.stdout.close()
        for attempt in range(6):
            try:
                self.profile.cleanup()
                return
            except OSError as error:
                if error.errno not in (errno.ENOTEMPTY, errno.EEXIST) or attempt == 5:
                    raise
                time.sleep(.05 * (attempt + 1))
