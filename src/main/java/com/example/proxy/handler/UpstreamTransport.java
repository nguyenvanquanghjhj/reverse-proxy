package com.example.proxy.handler;

import com.example.proxy.backend.BackendServer;
import com.example.proxy.config.ProxyConfig;
import com.example.proxy.util.AppLogger;
import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicBoolean;

/** Bounded HTTP/1.1 transport with optional keep-alive reuse for read-only requests. */
public final class UpstreamTransport implements AutoCloseable {
    private static final AppLogger log = AppLogger.of(UpstreamTransport.class);
    private static final Set<String> HOP_HEADERS = Set.of("connection", "keep-alive", "proxy-connection",
            "proxy-authenticate", "proxy-authorization", "te", "trailer", "transfer-encoding", "upgrade");
    private final int connectTimeoutMs, readTimeoutMs, requestTimeoutMs, maxBodyBytes, maxHeaderBytes;
    private final int maxHeaderCount, maxChunkMetadataBytes;
    private final boolean pooling;
    private final int maxIdlePerBackend;
    private final long idleTtlNanos;
    private final Map<String, ArrayDeque<IdleSocket>> idleSockets = new HashMap<>();
    private record IdleSocket(Socket socket,long sinceNanos) {}
    private long poolHits, poolMisses, poolDiscards;
    private final Set<Socket> activeSockets = ConcurrentHashMap.newKeySet();
    private final AtomicBoolean closed = new AtomicBoolean();
    private final com.example.proxy.metrics.TransportMetrics metrics = new com.example.proxy.metrics.TransportMetrics();
    public String metricsJson() { return metrics.json(); }
    private final ScheduledThreadPoolExecutor deadlines = new ScheduledThreadPoolExecutor(1,
            Thread.ofPlatform().daemon().name("upstream-deadlines").factory());

    public UpstreamTransport(ProxyConfig config) {
        this(config.getConnectTimeoutMs(), config.getReadTimeoutMs(), config.getRequestTimeoutMs(),
                config.getMaxBodyBytes(), config.getMaxHeaderBytes(), config.getMaxHeaderCount(), config.getMaxChunkMetadataBytes(),
                 config.isConnectionPoolEnabled(), config.getUpstreamIdlePerBackend(), config.getUpstreamIdleTtlMs());
    }
    public UpstreamTransport(int connectTimeoutMs, int readTimeoutMs, int requestTimeoutMs,
                             int maxBodyBytes, int maxHeaderBytes) {
        this(connectTimeoutMs, readTimeoutMs, requestTimeoutMs, maxBodyBytes, maxHeaderBytes, 100, ProxyConfig.DEFAULT_MAX_CHUNK_METADATA_BYTES, false, 4, 10000);
    }
    private UpstreamTransport(int connectTimeoutMs, int readTimeoutMs, int requestTimeoutMs,
                               int maxBodyBytes, int maxHeaderBytes, int maxHeaderCount, int maxChunkMetadataBytes,
                               boolean pooling, int maxIdlePerBackend, int idleTtlMs) {
        if (connectTimeoutMs <= 0 || readTimeoutMs <= 0 || requestTimeoutMs <= 0 || maxBodyBytes <= 0 || maxHeaderBytes <= 0 || maxHeaderCount <= 0 || maxChunkMetadataBytes <= 0)
            throw new IllegalArgumentException("Timeouts and limits must be positive");
        this.connectTimeoutMs = connectTimeoutMs;
        this.readTimeoutMs = readTimeoutMs;
        this.requestTimeoutMs = requestTimeoutMs;
        this.maxBodyBytes = maxBodyBytes;
        this.maxHeaderBytes = maxHeaderBytes;
        this.maxHeaderCount = maxHeaderCount;
        this.maxChunkMetadataBytes = maxChunkMetadataBytes;
        this.pooling=pooling;this.maxIdlePerBackend=maxIdlePerBackend;
        this.idleTtlNanos=TimeUnit.MILLISECONDS.toNanos(idleTtlMs);
        deadlines.setRemoveOnCancelPolicy(true);
        if (pooling) deadlines.scheduleAtFixedRate(this::expireIdle, 5, 5, TimeUnit.SECONDS);
    }
    public record Response(int status, Map<String, List<String>> headers, byte[] body) { }
    public synchronized String connectionPoolJson() {
        int idleCount=idleSockets.values().stream().mapToInt(ArrayDeque::size).sum();
        return "{\"enabled\":"+pooling+",\"idle\":"+idleCount
            +",\"hits\":"+poolHits+",\"misses\":"+poolMisses+",\"discards\":"+poolDiscards+"}";
    }
    private synchronized Socket borrowIdle(String endpoint) {
        var q=idleSockets.get(endpoint);
        while(q!=null&&!q.isEmpty()) {
            var entry=q.removeLast();
            boolean pendingData;
            try { pendingData=entry.socket().getInputStream().available()>0; }
            catch(IOException unusable) { pendingData=true; }
            if (System.nanoTime()-entry.sinceNanos() >= idleTtlNanos || (entry.socket().isClosed() || !entry.socket().isConnected()
                    || entry.socket().isInputShutdown() || entry.socket().isOutputShutdown()) || pendingData) {
                closeQuietly(entry.socket());poolDiscards++;continue;
            }
            poolHits++;return entry.socket();
        }
        poolMisses++;return null;
    }
    private synchronized boolean returnIdle(String endpoint,Socket socket) {
        if(closed.get() || socket.isClosed())return false;
        var q=idleSockets.computeIfAbsent(endpoint,ignored->new ArrayDeque<>());
        if(q.size()>=maxIdlePerBackend)return false;
        q.addLast(new IdleSocket(socket,System.nanoTime()));return true;
    }
    private synchronized void expireIdle() {
        long now=System.nanoTime();
        for(var queue:idleSockets.values()) queue.removeIf(entry -> {
            boolean expired=now-entry.sinceNanos()>=idleTtlNanos || entry.socket().isClosed();
            if(expired){closeQuietly(entry.socket());poolDiscards++;}return expired;
        });
    }
    public int activeSocketCount() { return activeSockets.size(); }
    public int deadlineTaskCount() { return deadlines.getQueue().size(); }
    public Response exchange(BackendServer backend, String method, URI uri,
                             Map<String, List<String>> headers, byte[] body) throws IOException {
        return exchange(backend.getHost(), backend.getPort(), method, uri, headers, body);
    }
    public Response exchange(String host, int port, String method, URI uri,
                             Map<String, List<String>> headers, byte[] body) throws IOException {
        return exchange(host, port, method, uri, headers, body,
                System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(requestTimeoutMs));
    }
    public Response exchange(BackendServer backend, String method, URI uri,
                             Map<String, List<String>> headers, byte[] body, long expires) throws IOException {
        return exchange(backend.host(), backend.port(), method, uri, headers, body, expires);
    }
    private Response exchange(String host, int port, String method, URI uri,
                              Map<String, List<String>> headers, byte[] body, long expires) throws IOException {
        if (body.length > maxBodyBytes) throw new BodyLimitException("Request body exceeds limit");
        if (host == null || !host.matches("[A-Za-z0-9._:-]+") || port < 1 || port > 65535)
            throw new ProtocolException("Invalid upstream address");
        if (!method.matches("[!#$%&'*+.^_`|~0-9A-Za-z-]+") || method.equals("CONNECT"))
            throw new ProtocolException("Unsupported request method");
        if (uri.isAbsolute() || uri.getRawAuthority() != null || uri.getRawFragment() != null)
            throw new ProtocolException("Only origin-form request targets are supported");
        String path = uri.getRawPath();
        if (path == null || !path.startsWith("/")) throw new ProtocolException("Invalid request target");
        String target = path + (uri.getRawQuery() == null ? "" : "?" + uri.getRawQuery());
        if (target.chars().anyMatch(c -> c <= 32 || c >= 127)) throw new ProtocolException("Request target must be ASCII encoded");
        for (var entry : headers.entrySet()) {
            if (!validHeaderName(entry.getKey()) || entry.getValue().stream().anyMatch(v -> !validHeaderValue(v)))
                throw new ProtocolException("Invalid request header");
        }
        Map<String, List<String>> normalized = new LinkedHashMap<>();
        headers.forEach((name, values) -> normalized.computeIfAbsent(name.toLowerCase(Locale.ROOT), ignored -> new ArrayList<>()).addAll(values));
        Framing requestFraming = framing(normalized);
        if (requestFraming.length >= 0 && requestFraming.length != body.length)
            throw new ProtocolException("Request Content-Length differs from buffered body");
        // Pool only read-only requests, and only responses with complete, self-delimited framing.
        boolean tryPool=pooling && body.length==0 && method.equals("GET");
        String endpoint=host+":"+port;
        String authority = (host.contains(":") && !host.startsWith("[") ? "[" + host + "]" : host) + ":" + port;
        StringBuilder head = new StringBuilder(method).append(' ').append(target).append(" HTTP/1.1\r\n")
                .append("Host: ").append(authority).append(tryPool?"\r\nConnection: keep-alive\r\n":"\r\nConnection: close\r\n")
                .append("Content-Length: ").append(body.length).append("\r\n");
        for (Map.Entry<String, List<String>> entry : endToEndHeaders(headers).entrySet()) {
            if (entry.getKey().equalsIgnoreCase("host") || entry.getKey().equalsIgnoreCase("content-length")) continue;
            if (!validHeaderName(entry.getKey())) throw new ProtocolException("Invalid header name");
            for (String value : entry.getValue()) {
                if (!validHeaderValue(value)) throw new ProtocolException("Invalid header value");
                head.append(entry.getKey()).append(": ").append(value).append("\r\n");
            }
        }
        head.append("\r\n");
        byte[] headBytes = head.toString().getBytes(StandardCharsets.ISO_8859_1);
        if (headBytes.length > maxHeaderBytes) throw new HeaderLimitException("Request headers exceed limit");
        long remaining = expires - System.nanoTime();
        if (remaining <= 0 || Thread.currentThread().isInterrupted()) throw new SocketTimeoutException("Request deadline exceeded");
        int remainingMs = (int) Math.min(Integer.MAX_VALUE, Math.max(1, TimeUnit.NANOSECONDS.toMillis(remaining)));
        Socket socket = tryPool ? borrowIdle(endpoint) : null;
        boolean reused=socket!=null;
        if(socket==null)socket=new Socket();
        final Socket requestSocket=socket;
        long exchangeStarted = System.nanoTime();
        boolean reusable=false;
        boolean success = false;
        metrics.started();
        try {
            activeSockets.add(socket);
            if (closed.get()) throw new IOException("Transport is closed");
            ScheduledFuture<?> deadline;
            try { deadline = deadlines.schedule(() -> closeQuietly(requestSocket), remaining, TimeUnit.NANOSECONDS); }
            catch (RejectedExecutionException shutdown) { throw new IOException("Transport is closed", shutdown); }
            try {
                long connecting = System.nanoTime();
                if(!reused)socket.connect(new InetSocketAddress(host, port), Math.min(connectTimeoutMs, remainingMs));
                long connected = System.nanoTime();
                if(!reused)metrics.connected(connected - connecting);
                socket.setSoTimeout(Math.min(readTimeoutMs, remainingMs));
                socket.setTcpNoDelay(true);
                OutputStream out = new BufferedOutputStream(socket.getOutputStream());
                out.write(headBytes);
                out.write(body);
                out.flush();
                metrics.written(headBytes.length + body.length);
                InputStream counted = new FilterInputStream(socket.getInputStream()) {
                    boolean first = true;
                    @Override public int read(byte[] bytes, int offset, int length) throws IOException {
                        int n = in.read(bytes, offset, length);
                        if (n > 0) { metrics.read(n); if (first) { first = false; metrics.firstByte(System.nanoTime() - connected); } }
                        return n;
                    }
                    @Override public int read() throws IOException {
                        int n = in.read();
                        if (n >= 0) { metrics.read(1); if (first) { first = false; metrics.firstByte(System.nanoTime() - connected); } }
                        return n;
                    }
                };
                var responseInput = new BufferedInputStream(counted);
                ParsedResponse parsed = readResponseFramed(responseInput, method);
                success = true;
                // No pipelining is issued: bytes beyond this response cannot belong to a future request.
                reusable=tryPool && parsed.reusable() && responseInput.available()==0;
                return parsed.response();
            } catch (IOException failure) {
                if (System.nanoTime() >= expires && !(failure instanceof SocketTimeoutException)) {
                    SocketTimeoutException timeout = new SocketTimeoutException("Upstream exchange deadline exceeded");
                    timeout.initCause(failure);
                    throw timeout;
                }
                throw failure;
            } finally { deadline.cancel(false); }
        } finally {
            activeSockets.remove(socket);
            if(!reusable || !returnIdle(endpoint,socket))closeQuietly(socket);
            metrics.finished(System.nanoTime()-exchangeStarted,success);
        }
    }
    private record ParsedResponse(Response response,boolean reusable) {}
    private ParsedResponse readResponseFramed(InputStream in, String method) throws IOException {
        HeaderBudget budget = new HeaderBudget(maxHeaderBytes, maxHeaderCount);
        for (int interim = 0; interim < 16; interim++) {
            String statusLine = readLine(in, maxHeaderBytes, budget);
            if (!validHeaderValue(statusLine) || !statusLine.matches("HTTP/1\\.[01] [1-5][0-9]{2}( .*)?")) throw new ProtocolException("Invalid upstream status line");
            int status = Integer.parseInt(statusLine.substring(9, 12));
            Map<String, List<String>> headers = readHeaders(in, budget);
            Framing framing = framing(headers);
            if (status == 101) throw new ProtocolException("Protocol upgrades are not supported");
            if ((status < 200 || status == 204) && (framing.length >= 0 || framing.chunked))
                throw new ProtocolException("Framing forbidden for this response status");
            if (status < 200) continue;
            boolean noBody = method.equals("HEAD") || status == 204 || status == 304;
            byte[] body;
            if (noBody) body = new byte[0];
            else if (framing.chunked) body = readChunked(in, budget);
            else if (framing.length >= 0) {
                if (framing.length > maxBodyBytes) throw new BodyLimitException("Upstream body exceeds limit");
                body = readExactly(in, (int) framing.length);
            } else body = readUntilEof(in);
            boolean keepAlive = statusLine.startsWith("HTTP/1.1 ")
                && (!noBody && (framing.chunked || framing.length >= 0))
                && !headers.getOrDefault("connection",List.of()).stream()
                    .anyMatch(v -> v.toLowerCase(Locale.ROOT).contains("close"));
            return new ParsedResponse(new Response(status, endToEndHeaders(headers), body),keepAlive);
        }
        throw new ProtocolException("Too many informational responses");
    }
    private Map<String, List<String>> readHeaders(InputStream in, HeaderBudget budget) throws IOException {
        Map<String, List<String>> headers = new LinkedHashMap<>();
        while (true) {
            String line = readLine(in, maxHeaderBytes, budget);
            if (line.isEmpty()) return headers;
            budget.header();
            int colon = line.indexOf(':');
            if (colon <= 0 || !validHeaderName(line.substring(0, colon))) throw new ProtocolException("Invalid upstream header");
            String rawValue = line.substring(colon + 1);
            if (!validHeaderValue(rawValue)) throw new ProtocolException("Invalid upstream header value");
            String value = rawValue.strip();
            headers.computeIfAbsent(line.substring(0, colon).toLowerCase(Locale.ROOT), ignored -> new ArrayList<>()).add(value);
        }
    }
    private record Framing(boolean chunked, long length) { }
    private Framing framing(Map<String, List<String>> headers) throws IOException {
        List<String> lengths = headers.get("content-length");
        List<String> encoding = headers.get("transfer-encoding");
        if (lengths != null && encoding != null) throw new ProtocolException("Ambiguous Content-Length and Transfer-Encoding");
        if (encoding != null) {
            if (encoding.size() != 1 || !encoding.getFirst().equalsIgnoreCase("chunked"))
                throw new ProtocolException("Unsupported or ambiguous transfer encoding");
            return new Framing(true, -1);
        }
        if (lengths == null) return new Framing(false, -1);
        // Exactly one unambiguous length; even identical duplicate fields are rejected.
        if (lengths.size() != 1 || !lengths.getFirst().matches("[0-9]+")) throw new ProtocolException("Invalid Content-Length");
        try { return new Framing(false, Long.parseLong(lengths.getFirst())); }
        catch (NumberFormatException e) { throw new ProtocolException("Content-Length overflow"); }
    }
    private byte[] readChunked(InputStream in, HeaderBudget budget) throws IOException {
        ByteArrayOutputStream body = new ByteArrayOutputStream();
        // Chỉ đọc phần framing qua lớp đếm; payload vẫn chịu giới hạn body riêng.
        InputStream metadata = new ChunkMetadataInput(in, maxChunkMetadataBytes);
        while (true) {
            String line = readLine(metadata, Math.min(maxHeaderBytes, 4096), null);
            if (!validHeaderValue(line)) throw new ProtocolException("Invalid chunk extension");
            String sizeText = line.split(";", 2)[0];
            if (!sizeText.matches("[0-9a-fA-F]+")) throw new ProtocolException("Invalid chunk size");
            long size;
            try { size = Long.parseLong(sizeText, 16); }
            catch (NumberFormatException e) { throw new ProtocolException("Chunk size overflow"); }
            if (size == 0) {
                Map<String, List<String>> trailers = readHeaders(metadata, budget);
                if (trailers.containsKey("content-length") || trailers.containsKey("transfer-encoding") || trailers.containsKey("host"))
                    throw new ProtocolException("Forbidden framing trailer");
                return body.toByteArray();
            }
            if (size > maxBodyBytes - body.size()) throw new BodyLimitException("Upstream body exceeds limit");
            copyExactly(in, body, (int) size);
            if (metadata.read() != '\r' || metadata.read() != '\n') throw new ProtocolException("Invalid chunk terminator");
        }
    }
    private byte[] readExactly(InputStream in, int length) throws IOException {
        ByteArrayOutputStream body = new ByteArrayOutputStream(Math.min(length, 8192));
        copyExactly(in, body, length);
        return body.toByteArray();
    }
    private static void copyExactly(InputStream in, OutputStream out, int length) throws IOException {
        byte[] buffer = new byte[Math.min(Math.max(length, 1), 8192)];
        int remaining = length;
        while (remaining > 0) {
            int count = in.read(buffer, 0, Math.min(buffer.length, remaining));
            if (count < 0) throw new EOFException("Truncated upstream response");
            out.write(buffer, 0, count);
            remaining -= count;
        }
    }
    private byte[] readUntilEof(InputStream in) throws IOException {
        ByteArrayOutputStream body = new ByteArrayOutputStream();
        byte[] buffer = new byte[8192];
        int count;
        while ((count = in.read(buffer)) >= 0) {
            if (count > maxBodyBytes - body.size()) throw new BodyLimitException("Upstream body exceeds limit");
            body.write(buffer, 0, count);
        }
        return body.toByteArray();
    }
    private static String readLine(InputStream in, int limit, HeaderBudget budget) throws IOException {
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        while (true) {
            int next = in.read();
            if (next < 0) throw new EOFException("Truncated upstream headers");
            if (budget != null) budget.consume();
            if (next == '\r') {
                if (in.read() != '\n') throw new ProtocolException("Expected CRLF");
                if (budget != null) budget.consume();
                return bytes.toString(StandardCharsets.ISO_8859_1);
            }
            if (next == '\n' || next == 0) throw new ProtocolException("Invalid line delimiter");
            if (bytes.size() >= limit) throw new HeaderLimitException("Upstream header line exceeds limit");
            bytes.write(next);
        }
    }
    public static Map<String, List<String>> endToEndHeaders(Map<String, List<String>> headers) {
        Set<String> excluded = new HashSet<>(HOP_HEADERS);
        headers.forEach((name, values) -> {
            if (name.equalsIgnoreCase("connection"))
                for (String value : values) for (String token : value.split(",")) excluded.add(token.trim().toLowerCase(Locale.ROOT));
        });
        Map<String, List<String>> clean = new LinkedHashMap<>();
        headers.forEach((name, values) -> { if (!excluded.contains(name.toLowerCase(Locale.ROOT))) clean.put(name, List.copyOf(values)); });
        return clean;
    }
    public static boolean validHeaderName(String name) { return name.matches("[!#$%&'*+.^_`|~0-9A-Za-z-]+"); }
    public static boolean validHeaderValue(String value) {
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            if ((c < 32 && c != '\t') || c == 127 || c > 255) return false;
        }
        return true;
    }
    private static void closeQuietly(Socket socket) {
        try { socket.close(); }
        catch (IOException failure) { log.warn("socket_close_failed error_type=" + failure.getClass().getSimpleName()); }
    }
    private static final class HeaderBudget {
        private int remaining, headers;
        HeaderBudget(int remaining, int headers) { this.remaining = remaining; this.headers = headers; }
        void header() throws HeaderLimitException { if (--headers < 0) throw new HeaderLimitException("Too many upstream headers"); }
        void consume() throws HeaderLimitException { if (--remaining < 0) throw new HeaderLimitException("Upstream headers exceed limit"); }
    }
    /** Giới hạn tổng số byte của size/extension, terminator và trailer trong một response. */
    private static final class ChunkMetadataInput extends InputStream {
        private final InputStream source;
        private int remaining;
        ChunkMetadataInput(InputStream source, int limit) { this.source = source; this.remaining = limit; }
        @Override public int read() throws IOException {
            if (remaining == 0) throw new ChunkMetadataLimitException("Metadata chunk của backend vượt giới hạn");
            int next = source.read();
            if (next >= 0) remaining--;
            return next;
        }
    }
    public static final class BodyLimitException extends IOException { public BodyLimitException(String message) { super(message); } }
    public static final class HeaderLimitException extends IOException { public HeaderLimitException(String message) { super(message); } }
    public static final class ChunkMetadataLimitException extends IOException { public ChunkMetadataLimitException(String message) { super(message); } }
    @Override public void close() {
        if (!closed.compareAndSet(false, true)) return;
        activeSockets.forEach(UpstreamTransport::closeQuietly);
        deadlines.shutdownNow();
        synchronized(this){ for(var queue:idleSockets.values()) for(var entry:queue)closeQuietly(entry.socket());idleSockets.clear(); }
    }
}
