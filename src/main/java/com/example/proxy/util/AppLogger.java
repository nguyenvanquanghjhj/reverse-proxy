package com.example.proxy.util;

import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.io.IOException;
import java.nio.file.Path;
import java.util.logging.FileHandler;
import java.util.logging.Formatter;
import java.util.logging.Level;
import java.util.logging.LogRecord;

/**
 * Nhật ký JSON có thời gian; launcher local chọn tệp xoay vòng.
 */
public class AppLogger {

    private static final DateTimeFormatter FORMATTER = DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss.SSS");
    private static final FileHandler FILE = openFile();

    private static FileHandler openFile() {
        String name = System.getProperty("pbl4.log.file");
        if (name == null || name.isBlank()) return null;
        try {
            var handler = new FileHandler(Path.of(name).toAbsolutePath() + ".%g", 2 * 1024 * 1024, 2, true);
            handler.setEncoding("UTF-8");
            handler.setFormatter(new Formatter() {
                @Override public String format(LogRecord record) { return record.getMessage() + "\n"; }
            });
            Runtime.getRuntime().addShutdownHook(new Thread(handler::close, "pbl4-log-close"));
            return handler;
        } catch (IOException | SecurityException | IllegalArgumentException failure) {
            System.err.println("{\"level\":\"WARN\",\"message\":\"File logging unavailable; using stderr\"}");
            return null;
        }
    }

    private final String tag;

    public AppLogger(String tag) {
        this.tag = tag;
    }

    public static AppLogger of(Class<?> clazz) {
        return new AppLogger(clazz.getSimpleName());
    }

    public void info(String msg) {
        log("INFO", msg);
    }

    public void warn(String msg) {
        log("WARN", msg);
    }

    public void error(String msg) {
        log("ERROR", msg);
    }

    public void error(String msg, Throwable t) {
        log("ERROR", msg + " | " + t.getClass().getSimpleName() + ": " + t.getMessage());
    }

    private void log(String level, String msg) {
        String time = LocalDateTime.now().format(FORMATTER);
        String event = "{\"time\":" + Json.quote(time) + ",\"level\":" + Json.quote(level)
                + ",\"logger\":" + Json.quote(tag) + ",\"message\":" + Json.quote(msg) + "}";
        if (FILE == null) System.err.println(event);
        else FILE.publish(new LogRecord(level.equals("ERROR") ? Level.SEVERE : level.equals("WARN") ? Level.WARNING : Level.INFO, event));
    }
}
