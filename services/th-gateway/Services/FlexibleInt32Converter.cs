using System.Text.Json;
using System.Text.Json.Serialization;

namespace TenderHive.Gateway.Services;

/// <summary>
/// A2A передаёт числа через protobuf Struct, поэтому целые идентификаторы приходят как <c>1.0</c>.
/// Принимаем только целые значения и отвергаем дробные, чтобы не терять данные.
/// </summary>
public sealed class FlexibleInt32Converter : JsonConverter<int>
{
    public override int Read(ref Utf8JsonReader reader, Type typeToConvert, JsonSerializerOptions options)
    {
        if (reader.TokenType == JsonTokenType.Number)
        {
            if (reader.TryGetInt32(out var value))
            {
                return value;
            }

            var number = reader.GetDouble();
            if (number >= int.MinValue && number <= int.MaxValue && Math.Truncate(number) == number)
            {
                return (int)number;
            }
        }

        throw new JsonException("Ожидалось целое число.");
    }

    public override void Write(Utf8JsonWriter writer, int value, JsonSerializerOptions options)
    {
        writer.WriteNumberValue(value);
    }
}
