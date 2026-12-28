import socket
import unittest
from unittest.mock import MagicMock, patch

import config
from modules import dns_resolver


class TestDnsResolver(unittest.TestCase):
    def setUp(self):
        self.orig_enable = getattr(config, "ENABLE_CUSTOM_DNS", True)
        self.orig_servers = list(getattr(config, "DNS_SERVERS", []))
        self.orig_force_v4 = getattr(config, "FORCE_IPV4", False)
        config.ENABLE_CUSTOM_DNS = True
        config.DNS_SERVERS = ["https://dns.google/resolve"]
        config.FORCE_IPV4 = False
        dns_resolver.clear_dns_cache()

    def tearDown(self):
        dns_resolver.uninstall_custom_dns()
        config.ENABLE_CUSTOM_DNS = self.orig_enable
        config.DNS_SERVERS = self.orig_servers
        config.FORCE_IPV4 = self.orig_force_v4
        dns_resolver.clear_dns_cache()

    def test_resolve_host_doh_returns_ip_and_caches(self):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "Answer": [
                {"type": 5, "data": "alias.example.", "TTL": 120},
                {"type": 1, "data": "104.21.37.233", "TTL": 300},
                {"type": 1, "data": "172.67.214.176", "TTL": 300},
            ]
        }
        with patch("modules.dns_resolver.httpx.get", return_value=mock_resp) as mock_get:
            ips1 = dns_resolver.resolve_host_doh("animepahe.pw", "A")
            ips2 = dns_resolver.resolve_host_doh("animepahe.pw", "A")

        self.assertEqual(ips1, ["104.21.37.233", "172.67.214.176"])
        self.assertEqual(ips2, ["104.21.37.233", "172.67.214.176"])
        mock_get.assert_called_once()

    def test_skips_doh_host_ip_and_localhost(self):
        with patch("modules.dns_resolver.httpx.get") as mock_get:
            self.assertEqual(dns_resolver.resolve_host_doh("dns.google", "A"), [])
            self.assertEqual(dns_resolver.resolve_host_doh("127.0.0.1", "A"), [])
            self.assertEqual(dns_resolver.resolve_host_doh("localhost", "A"), [])
            mock_get.assert_not_called()

    def test_install_hooks_getaddrinfo_and_uses_doh(self):
        fake_v4 = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("172.67.214.176", 443))]
        with patch.object(dns_resolver, "_ORIG_GETADDRINFO", return_value=fake_v4) as mock_orig, \
             patch.object(dns_resolver, "resolve_host_doh", side_effect=[["172.67.214.176"], []]) as mock_doh:
            self.assertTrue(dns_resolver.install_custom_dns())
            res = socket.getaddrinfo("animepahe.pw", 443, socket.AF_UNSPEC, socket.SOCK_STREAM)

        self.assertEqual(res, fake_v4)
        mock_doh.assert_any_call("animepahe.pw", "A", doh_urls=["https://dns.google/resolve"])
        mock_orig.assert_called_once_with("172.67.214.176", 443, socket.AF_INET, socket.SOCK_STREAM, 0, 0)

    def test_install_falls_back_to_os_dns_when_doh_empty(self):
        os_res = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.2.3.4", 443))]
        with patch.object(dns_resolver, "_ORIG_GETADDRINFO", return_value=os_res) as mock_orig, \
             patch.object(dns_resolver, "resolve_host_doh", return_value=[]):
            dns_resolver.install_custom_dns()
            res = socket.getaddrinfo("example.com", 443, socket.AF_INET, socket.SOCK_STREAM)

        self.assertEqual(res, os_res)
        mock_orig.assert_called_once_with("example.com", 443, socket.AF_INET, socket.SOCK_STREAM, 0, 0)

    def test_disabled_config_does_not_install(self):
        config.ENABLE_CUSTOM_DNS = False
        self.assertFalse(dns_resolver.install_custom_dns())

    def test_resolve_host_doh_uses_proxy_when_configured(self):
        orig_proxy = getattr(config, "PROXY_URL", "")
        config.PROXY_URL = "http://127.0.0.1:7890"
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"Answer": [{"type": 1, "data": "104.21.37.233", "TTL": 300}]}
        try:
            with patch("modules.dns_resolver.httpx.get", return_value=mock_resp) as mock_get:
                ips = dns_resolver.resolve_host_doh("proxy-test.example", "A")
            self.assertEqual(ips, ["104.21.37.233"])
            self.assertEqual(mock_get.call_args.kwargs.get("proxy"), "http://127.0.0.1:7890")
        finally:
            config.PROXY_URL = orig_proxy


if __name__ == "__main__":
    unittest.main()
