package com.example.proxy;

import com.example.proxy.util.AppLogger;
import com.example.shop.JsonCodec;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Comparator;
import java.util.concurrent.TimeUnit;

/** Exercise real rotation, UTF-8 JSON and a failed file destination in separate JVMs. */
public final class AppLoggerTest {
    private static void check(boolean value, String message) {
        if (!value) throw new AssertionError(message);
    }
    public static final class Writer {
        public static void main(String[] args) {
            var log = AppLogger.of(Writer.class);
            for (int i = 0; i < Integer.parseInt(args[0]); i++)
                log.info("entry=" + i + " Mộc " + "x".repeat(500));
        }
    }
    private static void run(Path target, Path console, int count) throws Exception {
        String executable = Path.of(System.getProperty("java.home"), "bin",
                System.getProperty("os.name").startsWith("Windows") ? "java.exe" : "java").toString();
        var child = new ProcessBuilder(executable, "-Dpbl4.log.file=" + target,
                "-cp", System.getProperty("java.class.path"), Writer.class.getName(), Integer.toString(count))
                .redirectErrorStream(true).redirectOutput(console.toFile()).start();
        if (!child.waitFor(30, TimeUnit.SECONDS)) {
            child.destroyForcibly(); child.waitFor(); throw new AssertionError("Logger child timed out");
        }
        check(child.exitValue() == 0, "Logging must not terminate the application");
    }
    public static void main(String[] args) throws Exception {
        Path temporary = Files.createDirectories(Path.of("target", "test-temp").toAbsolutePath().normalize());
        Path root = Files.createTempDirectory(temporary, "logger-").toAbsolutePath().normalize();
        check(!Files.isSymbolicLink(root), "The test owns a regular temporary directory");
        try {
            run(root.resolve("proxy.log"), root.resolve("console"), 14000);
            var logs = Files.list(root);
            java.util.List<Path> files;
            try (logs) { files = logs.filter(p -> p.getFileName().toString().matches("proxy\\.log\\.[01]")).toList(); }
            check(files.size() == 2, "Only two generations are retained");
            boolean latest = false;
            for (Path file : files) {
                check(Files.size(file) <= 2 * 1024 * 1024 + 2048, "Each generation stays within the limit plus one record");
                for (String line : Files.readAllLines(file, StandardCharsets.UTF_8)) {
                    JsonCodec.parse(line.getBytes(StandardCharsets.UTF_8));
                    check(line.contains("Mộc"), "Vietnamese text is preserved");
                    latest |= line.contains("entry=13999 ");
                }
            }
            check(latest, "Rotation retains the newest entry");
            check(Files.size(root.resolve("console")) == 0, "File mode does not duplicate request logs to stderr");
            Path blocked = root.resolve("blocked"); Files.writeString(blocked, "preserve");
            run(blocked.resolve("proxy.log"), root.resolve("fallback"), 1);
            String fallback = Files.readString(root.resolve("fallback"), StandardCharsets.UTF_8);
            check(fallback.contains("File logging unavailable") && fallback.contains("entry=0"), "Failed file setup falls back to stderr");
            check(Files.readString(blocked).equals("preserve"), "An existing file is not overwritten");
        } finally {
            try (var paths = Files.walk(root)) {
                for (Path file : paths.sorted(Comparator.reverseOrder()).toList()) {
                    check(file.toAbsolutePath().startsWith(root), "Cleanup remains inside the owned temporary directory");
                    Files.deleteIfExists(file);
                }
            }
        }
    }
}
