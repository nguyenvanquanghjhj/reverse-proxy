package com.example.proxy.server;

import java.net.InetAddress;

public final class PdfLabAccessPolicyTest {
    public static void main(String[] args) throws Exception {
        check(ReverseProxyServer.isLocalProxyPeer(InetAddress.getByName("127.0.0.1"), "10.10.58.133"),
                "loopback operator is local");
        check(ReverseProxyServer.isLocalProxyPeer(InetAddress.getByName("10.10.58.133"), "10.10.58.133"),
                "proxy host using its configured LAN address is local");
        check(!ReverseProxyServer.isLocalProxyPeer(InetAddress.getByName("10.10.58.138"), "10.10.58.133"),
                "another LAN machine is not the proxy operator");
        check(!ReverseProxyServer.isLocalProxyPeer(InetAddress.getByName("10.10.58.133"), "0.0.0.0"),
                "wildcard bind does not authorize remote peers");
        System.out.println("PdfLabAccessPolicyTest PASS: loopback and proxy-host access only");
    }

    private static void check(boolean value, String message) {
        if (!value) throw new AssertionError(message);
    }
}
