"""A direct, private connection from a phone's browser on the same Wi-Fi, with no server in between.

The page on the phone is loaded over https, and browsers do not let such a page call a plain address at home. They do allow
a WebRTC data channel. That normally needs a go-between to introduce the two sides; here the code scanned while pairing
already holds everything the phone must know about this computer: where it is, a password, and its certificate's fingerprint.
This side is "ICE lite" (RFC 8445): it only answers, so it needs to know nothing about the phone beforehand.

Everything travels over UDP, on the same port number as the app's own pages.
"""
import asyncio
import collections
import datetime
import hashlib
import hmac
import json
import logging
import secrets
import socket
import struct
import threading
import zlib

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from OpenSSL import SSL

from .config import write_private

COOKIE = 0x2112A442
FRAME, MAX_MESSAGE = 16000, 48 * 1024 * 1024
DATAGRAM = 1200
IDLE = 40                                               # a browser checks the connection every few seconds


class Identity:
    """What a paired phone recognizes this computer by. Losing it means pairing again."""

    def __init__(self, path):
        try:
            saved = json.loads(path.read_text())
        except (OSError, ValueError):
            saved = self._new()
        if "key_phrase" not in saved:                   # version 1.3.0 and older had only the check page
            saved.update(key_phrase=secrets.token_hex(16), library=secrets.token_hex(8))
            write_private(path, json.dumps(saved))
        self.path, self.saved = path, saved
        self.user, self.password, self.key_phrase, self.library = saved["user"], saved["password"], saved["key_phrase"], saved["library"]
        self.key = serialization.load_pem_private_key(saved["key"].encode(), None)
        self.certificate = x509.load_pem_x509_certificate(saved["certificate"].encode())
        self.fingerprint = self.certificate.fingerprint(hashes.SHA256()).hex()

    def change_key(self):
        """Phones still find the computer, so it can tell them that they have to be paired again."""
        self.key_phrase = self.saved["key_phrase"] = secrets.token_hex(16)
        write_private(self.path, json.dumps(self.saved))

    @staticmethod
    def _new():
        key, now = ec.generate_private_key(ec.SECP256R1()), datetime.datetime.now(datetime.timezone.utc)
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Lead Sheets")])
        certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
                       .not_valid_before(now - datetime.timedelta(days=2)).not_valid_after(now + datetime.timedelta(days=36500)).sign(key, hashes.SHA256()))
        return {"user": secrets.token_hex(4), "password": secrets.token_hex(16), "certificate": certificate.public_bytes(serialization.Encoding.PEM).decode(),
                "key": key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()}

    def context(self):
        context = SSL.Context(SSL.DTLS_METHOD)
        # The phone proves itself inside the channel, so whichever certificate its browser made up is fine.
        context.set_verify(SSL.VERIFY_PEER | SSL.VERIFY_FAIL_IF_NO_PEER_CERT, lambda *_: True)
        context.use_certificate(self.certificate)
        context.use_privatekey(self.key)
        context.set_options(SSL.OP_NO_QUERY_MTU)
        return context


def answer_check(data, user, password, address):
    """The reply to a browser's STUN connectivity check, or None when it does not know the password."""
    if len(data) < 20:
        return None
    kind, length, cookie = struct.unpack("!HHI", data[:8])
    if kind != 0x0001 or cookie != COOKIE or len(data) != 20 + length:
        return None
    at, name, proven = 20, None, False
    while at + 4 <= len(data):
        attribute, size = struct.unpack("!HH", data[at:at + 4])
        value = data[at + 4:at + 4 + size]
        if attribute == 0x0006:
            name = value.decode("utf-8", "replace")
        elif attribute == 0x0008:
            covered = data[:2] + struct.pack("!H", at + 4) + data[4:at]
            proven = hmac.compare_digest(value, hmac.new(password.encode(), covered, hashlib.sha1).digest())
            break
        at += 4 + size + -size % 4
    if not proven or not name or name.partition(":")[0] != user:
        return None
    host = socket.inet_pton(socket.AF_INET, address[0])
    mask = struct.pack("!I", COOKIE)
    mapped = struct.pack("!BBH", 0, 1, address[1] ^ (COOKIE >> 16)) + bytes(a ^ b for a, b in zip(host, mask))
    body = struct.pack("!HH", 0x0020, len(mapped)) + mapped
    head = lambda extra: struct.pack("!HH", 0x0101, len(body) + extra) + data[4:20]
    body += struct.pack("!HH", 0x0008, 20) + hmac.new(password.encode(), head(24) + body, hashlib.sha1).digest()
    return head(8) + body + struct.pack("!HHI", 0x8028, 4, zlib.crc32(head(8) + body) ^ 0x5354554E)


class Encrypted:
    """DTLS for one phone, in the shape the data channel code expects of its transport."""

    def __init__(self, context, send):
        self.state, self._role, self._send, self._receiver = "connecting", "server", send, None
        self.tls = SSL.Connection(context)
        self.tls.set_ciphertext_mtu(DATAGRAM)
        self.tls.set_accept_state()
        self.connected, self.closed = asyncio.Event(), asyncio.Event()

    async def handle(self, datagram):
        self.tls.bio_write(datagram)
        if self.state == "connecting":
            self._shake()
        while self.state == "connected":
            try:
                data = self.tls.recv(65536)
            except SSL.WantReadError:
                break
            except SSL.Error:
                self.close()
                break
            if self._receiver and data:
                await self._receiver._handle_data(data)
        self._flush()

    def _shake(self):
        try:
            self.tls.do_handshake()
        except SSL.WantReadError:
            pass
        except SSL.Error:
            self.close()
        else:
            self.state = "connected"
            self.connected.set()
        self._flush()

    async def keep_trying(self):
        """Datagrams can be lost, so an unanswered part of the handshake is sent again."""
        while self.state == "connecting":
            wait = self.tls.DTLSv1_get_timeout()
            await asyncio.sleep(.2 if wait is None else max(wait, .05))
            if self.state == "connecting" and wait is not None:
                self.tls.DTLSv1_handle_timeout()
                self._flush()

    def _flush(self):
        data = b""
        while True:
            try:
                data += self.tls.bio_read(65536)
            except SSL.Error:
                break
        # Several records may share a datagram, but none may be split over two.
        start = at = 0
        while at < len(data):
            end = at + 13 + int.from_bytes(data[at + 11:at + 13], "big")
            if end - start > DATAGRAM and at > start:
                self._send(data[start:at])
                start = at
            at = end
        if start < len(data):
            self._send(data[start:])

    async def _send_data(self, data):
        if self.state != "connected":
            raise ConnectionError
        self.tls.send(data)
        self._flush()

    def _register_data_receiver(self, receiver):
        self._receiver = receiver

    def _unregister_data_receiver(self, _):
        self._receiver = None

    def close(self):
        if self.state != "closed":
            self.state = "closed"
            self.closed.set()
            self.connected.set()


class Session:
    """One phone, from its first packet until it goes quiet."""

    def __init__(self, link, send):
        self.link, self.seen, self.trusted = link, asyncio.get_running_loop().time(), False
        self.encrypted = Encrypted(link.context, send)
        self.incoming = collections.deque()
        self.running = asyncio.create_task(self._run())

    async def packet(self, data):
        self.seen = asyncio.get_running_loop().time()
        await self.encrypted.handle(data)

    async def _run(self):
        from .sctp.rtcdatachannel import RTCSctpTransport    # this order, because the two files import each other
        from .sctp.rtcsctptransport import RTCSctpCapabilities
        tries = asyncio.create_task(self.encrypted.keep_trying())
        channels = RTCSctpTransport(self.encrypted)
        channels.on("datachannel", lambda channel: asyncio.create_task(self._serve(channel)))
        try:
            await asyncio.wait_for(self.encrypted.connected.wait(), 20)
            if self.encrypted.state == "connected":
                await channels.start(RTCSctpCapabilities(maxMessageSize=65536), 5000)
            while not self.encrypted.closed.is_set() and asyncio.get_running_loop().time() - self.seen < IDLE:
                try:
                    await asyncio.wait_for(self.encrypted.closed.wait(), 5)
                except TimeoutError:
                    pass
        except TimeoutError:
            pass
        finally:
            tries.cancel()
            try:
                await channels.stop()
            except Exception:                           # the phone has already left
                pass
            self.encrypted.close()
            self.link.forget(self)

    async def _serve(self, channel):
        """Requests on one channel are answered one after another. A message is cut into frames that end with a zero flag."""
        messages, parts, size = asyncio.Queue(), [], 0
        room = asyncio.Event()
        channel.bufferedAmountLowThreshold = 256 * 1024
        channel.on("bufferedamountlow", room.set)
        channel.on("close", lambda: messages.put_nowait(None))

        @channel.on("message")
        def frame(data):
            nonlocal parts, size
            if not isinstance(data, bytes) or not data:
                return
            parts.append(data[1:])
            size += len(data)
            if size > MAX_MESSAGE:
                self.encrypted.close()
            elif not data[0]:
                messages.put_nowait(b"".join(parts))
                parts, size = [], 0

        closed = asyncio.create_task(self.encrypted.closed.wait())
        closed.add_done_callback(lambda _: messages.put_nowait(None))
        while (message := await messages.get()) is not None:
            try:
                length = int.from_bytes(message[:4], "big")
                reply, body = await asyncio.to_thread(self.link.answer, self, json.loads(message[4:4 + length]), message[4 + length:])
            except Exception:
                logging.exception("A request from a phone failed")
                reply, body = {"error": "That did not work on the computer. Nothing was changed."}, b""
            header = json.dumps(reply, ensure_ascii=False).encode()
            whole = memoryview(len(header).to_bytes(4, "big") + header + body)
            for at in range(0, len(whole), FRAME):
                if channel.bufferedAmount > 1024 * 1024:
                    room.clear()
                    waiting = asyncio.create_task(room.wait())
                    await asyncio.wait([waiting, closed], return_when=asyncio.FIRST_COMPLETED)
                    waiting.cancel()
                if channel.readyState != "open":
                    return
                channel.send((b"\0" if at + FRAME >= len(whole) else b"\1") + bytes(whole[at:at + FRAME]))
        closed.cancel()


class Link:
    """Listens for paired phones. `answer(session, request, body)` returns a reply and its bytes; it runs on a worker thread."""

    def __init__(self, identity, port, answer, host="0.0.0.0"):
        self.identity, self.port, self.answer, self.host = identity, port, answer, host
        self.context, self.sessions, self.udp = identity.context(), {}, None
        self.loop, self.ready, self.listening = asyncio.new_event_loop(), threading.Event(), False

    def start(self):
        self.thread = threading.Thread(target=self._thread, name="phones", daemon=True)
        self.thread.start()
        self.ready.wait(10)
        return self

    def stop(self):
        """Returns once the port is free, so that a new link can listen there."""
        def close():
            for session in list(self.sessions.values()):
                session.encrypted.close()
            if self.udp:
                self.udp.close()
            self.listening = False
            self.loop.call_later(.1, self.loop.stop)
        if self.loop.is_running():
            self.loop.call_soon_threadsafe(close)
            self.thread.join(5)

    def _thread(self):
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self._listen())
            self.listening = True
        except OSError:
            logging.warning("Phones cannot connect directly: port %s is in use", self.port)
            return
        finally:
            self.ready.set()
        self.loop.run_forever()

    async def _listen(self):
        link = self

        class Datagrams(asyncio.DatagramProtocol):
            def datagram_received(self, data, address):
                link._received(address, data, lambda packet: link.udp.sendto(packet, address))

            def error_received(self, _):
                pass

        self.udp, _ = await self.loop.create_datagram_endpoint(Datagrams, local_addr=(self.host, self.port))

    def _received(self, address, data, send):
        """A phone must pass the password check before anything else it sends is looked at."""
        if not data:
            return
        session = self.sessions.get(address)
        if data[0] < 4:
            reply = answer_check(data, self.identity.user, self.identity.password, address)
            if reply:
                if not session and len(self.sessions) < 40:
                    self.sessions[address] = session = Session(self, send)
                if session:
                    session.seen = self.loop.time()
                    send(reply)
        elif session and 19 < data[0] < 64:
            # Strictly in order: one task works through the packets, and new ones line up behind it.
            session.incoming.append(data)
            if len(session.incoming) == 1:
                self.loop.create_task(self._drain(session))

    @staticmethod
    async def _drain(session):
        while session.incoming:
            await session.packet(session.incoming[0])
            session.incoming.popleft()

    def forget(self, session):
        for address, known in list(self.sessions.items()):
            if known is session:
                del self.sessions[address]
