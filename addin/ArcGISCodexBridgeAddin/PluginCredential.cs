using System.Security.Cryptography;
using System.Text;

namespace ArcGISCodexBridgeAddin;

internal static class PluginCredential
{
    // Domain separation: the HTTP client must never receive the queue signing key.
    internal static string Derive(byte[] key, string nonce) => Convert.ToHexString(
        HMACSHA256.HashData(key, Encoding.ASCII.GetBytes("arcgis-pro-mcp/loopback/v1/" + nonce))).ToLowerInvariant();

    internal static string Proof(byte[] key, int port, string nonce) => Convert.ToHexString(
        HMACSHA256.HashData(key, Encoding.ASCII.GetBytes($"arcgis-pro-mcp/host/v1/{port}/{nonce}"))).ToLowerInvariant();
}
