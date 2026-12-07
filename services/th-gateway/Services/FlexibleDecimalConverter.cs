using System.Globalization;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace TenderHive.Gateway.Services;

/// <summary>
/// Python-сервисы сериализуют <c>Decimal</c> как строку (Pydantic <c>model_dump(mode="json")</c>).
/// Принимаем и строку, и число, чтобы снимки Workbench читались без потери точности.
/// </summary>
public sealed class FlexibleDecimalConverter : JsonConverter<decimal>
{
    public override decimal Read(ref Utf8JsonReader reader, Type typeToConvert, JsonSerializerOptions options)
    {
        if (reader.TokenType == JsonTokenType.Number)
        {
            return reader.GetDecimal();
        }

        if (reader.TokenType == JsonTokenType.String &&
            decimal.TryParse(reader.GetString(), NumberStyles.Float, CultureInfo.InvariantCulture, out var value))
        {
            return value;
        }

        throw new JsonException("Ожидалось десятичное число или десятичная строка.");
    }

    public override void Write(Utf8JsonWriter writer, decimal value, JsonSerializerOptions options)
    {
        writer.WriteNumberValue(value);
    }
}
