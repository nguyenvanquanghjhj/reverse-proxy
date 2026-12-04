package com.example.shop;

import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.SQLException;

/** Base schema retained for the complete Store migration history. */
public final class SchemaMigrations {
    private SchemaMigrations() { }
    public static void applyBase(Database db) throws SQLException {
        db.with(c -> {
                c.setAutoCommit(false);
                try(var s=c.createStatement()) {
                    s.execute("SELECT pg_advisory_xact_lock(72851404)");
                    s.execute("CREATE TABLE IF NOT EXISTS shop_schema_version(version INTEGER PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL DEFAULT now())");
                    boolean exists;
                    try(var r=s.executeQuery("SELECT version FROM shop_schema_version WHERE version=1")) { exists=r.next(); }
                    if(!exists) executeFile(c,"db/migrations/V001__shop.sql");
                    c.commit();
                } catch(SQLException | RuntimeException e) { c.rollback(); throw e; }
                return null;
        });
    }
    private static void executeFile(java.sql.Connection c, String path) throws SQLException {
        try (var s = c.createStatement()) { s.execute(Files.readString(Path.of(path))); }
        catch (java.io.IOException e) { throw new SQLException("Unable to read SQL migration", e); }
    }
}
