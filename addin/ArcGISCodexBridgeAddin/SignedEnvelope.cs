using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace ArcGISCodexBridgeAddin;

/// Wire format shared by the file queue and the private runtime pipe.
internal static class SignedEnvelope
{
    private const string Version = "hmac-sha256-v1";

    internal static string Create(object payload, byte[] key)
    {
        var json = JsonSerializer.Serialize(payload);
        var signature = HMACSHA256.HashData(key, Encoding.UTF8.GetBytes(json));
        return JsonSerializer.Serialize(new
        {
            payload_json = json,
            signature = Convert.ToHexString(signature).ToLowerInvariant(),
            signature_version = Version,
        });
    }

    internal static JsonDocument Open(string envelopeJson, byte[] key)
    {
        using var envelope = JsonDocument.Parse(envelopeJson);
        var root = envelope.RootElement;
        if (root.ValueKind != JsonValueKind.Object
            || !root.TryGetProperty("signature_version", out var version)
            || version.ValueKind != JsonValueKind.String || !version.ValueEquals(Version)
            || !root.TryGetProperty("payload_json", out var payload)
            || payload.ValueKind != JsonValueKind.String
            || !root.TryGetProperty("signature", out var signature)
            || signature.ValueKind != JsonValueKind.String || signature.GetString()!.Length != 64)
            throw new InvalidOperationException("The bridge envelope is unsigned or malformed.");

        byte[] supplied;
        try { supplied = Convert.FromHexString(signature.GetString()!); }
        catch (FormatException ex) { throw new InvalidOperationException("Malformed bridge signature.", ex); }
        var json = payload.GetString()!;
        var expected = HMACSHA256.HashData(key, Encoding.UTF8.GetBytes(json));
        if (!CryptographicOperations.FixedTimeEquals(supplied, expected))
            throw new UnauthorizedAccessException("Bridge signature verification failed.");
        return JsonDocument.Parse(json);
    }

    internal static string SafeErrorMessage(Exception exception)
    {
        var message = string.IsNullOrWhiteSpace(exception.Message)
            ? exception.GetType().Name : exception.Message.Trim();
        message = Regex.Replace(message, @"(?i)(?:[a-z]:[\\/]|\\\\)[^\r\n]*", "<path>");
        return message.Length <= 1000 ? message : message[..997] + "...";
    }
}
