import unittest
from unittest.mock import patch

from bgeneral_mcp.server import main, parse_cli_args


class TestTransportCli(unittest.TestCase):
    def test_defaults_to_stdio(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            args = parse_cli_args([])
        self.assertEqual(args.transport, "stdio")
        self.assertEqual(args.host, "127.0.0.1")
        self.assertEqual(args.port, 8765)
        self.assertEqual(args.path, "/mcp")

    def test_streamable_http_cli_flags(self) -> None:
        with patch("bgeneral_mcp.server.mcp.run") as mock_run:
            main(["--transport", "streamable-http", "--host", "127.0.0.1", "--port", "8765"])
        mock_run.assert_called_once_with(
            transport="streamable-http",
            host="127.0.0.1",
            port=8765,
            streamable_http_path="/mcp",
        )

    def test_streamable_http_rejects_non_loopback_host(self) -> None:
        with self.assertRaises(ValueError):
            main(["--transport", "streamable-http", "--host", "0.0.0.0"])


if __name__ == "__main__":
    unittest.main()
