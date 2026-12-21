package com.example.proxy.server;

import com.example.proxy.backend.BackendServer;
import java.net.InetAddress;
import java.util.List;

public final class PdfLabAccessPolicyTest {
    public static void main(String[] args) throws Exception {
        var nodes = List.of(new BackendServer("10.10.58.133", 9001, 8),
                new BackendServer("10.10.58.138", 9002, 8),
                new BackendServer("10.10.59.142", 9003, 8));
        check(ReverseProxyServer.isPdfLabPeer(InetAddress.getByName("127.0.0.1"), "10.10.58.133", nodes),
                "loopback access is allowed");
        for (String address : List.of("10.10.58.133", "10.10.58.138", "10.10.59.142"))
            check(ReverseProxyServer.isPdfLabPeer(InetAddress.getByName(address), "10.10.58.133", nodes),
                    "configured node access is allowed: " + address);
        check(!ReverseProxyServer.isPdfLabPeer(InetAddress.getByName("10.10.58.99"), "10.10.58.133", nodes),
                "unconfigured LAN peer is denied");
        check(!ReverseProxyServer.isPdfLabPeer(InetAddress.getByName("10.10.58.99"), "0.0.0.0", nodes),
                "wildcard bind does not authorize unknown peers");
        System.out.println("PdfLabAccessPolicyTest PASS: only loopback and configured node peers are allowed");
    }

    private static void check(boolean value, String message) {
        if (!value) throw new AssertionError(message);
    }
}
