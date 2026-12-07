using System.Text.Json;

namespace TenderHive.Contracts;

public sealed record DemoAttachment(string Name, string ContentType, string ContentBase64);

public sealed record DemoFacts(
    decimal Quantity,
    int OfferValidityWorkdays,
    decimal UnitCost,
    decimal OfferPrice,
    decimal AvailableQuantity,
    decimal? PenaltyDailyPercent = null,
    DateOnly? DeliveryDeadline = null);

public sealed record DemoRunInput(
    string Title, IReadOnlyList<DemoAttachment> Documents, DemoFacts? Facts = null, string? Context = null,
    string? LotId = null, DemoAttachment? SupplierOffersCsv = null, DemoAttachment? OwnStockCsv = null,
    bool NoOwnStock = false, decimal? BudgetByn = null, decimal? TargetMarginPercent = null);

public sealed record DemoRequirementSourceDto(Guid FileId, int Page, Guid BlockId, IReadOnlyList<double> Bbox);

public sealed record DemoExtractedRequirementDto(
    Guid RequirementId, string Text, string Kind, bool Mandatory, JsonElement? Value,
    string? Unit, DemoRequirementSourceDto Source, double Confidence, bool NeedsReview);

public sealed record DemoExtractionDto(
    string Status, IReadOnlyList<DemoExtractedRequirementDto> Requirements, IReadOnlyList<string> Warnings);

public sealed record DemoRequirementCorrection(Guid RequirementId, string Text, JsonElement? Value);

public sealed record DemoExtractionConfirmation(
    DemoFacts Facts, string Context, IReadOnlyList<DemoRequirementCorrection> Requirements);

public sealed record DemoSupplyConfirmation(decimal Quantity, DateOnly DeliveryDate, decimal AdditionalCost);

public sealed record DemoDecisionInput(
    Guid CardId, string Decision, string? Comment = null, DemoSupplyConfirmation? SupplyConfirmation = null);

public sealed record DemoDocumentDto(string Name, long Size, Guid? FileId = null);

public sealed record DemoMessageDto(
    Guid Id, string Agent, string To, string Status, string Text, DateTimeOffset At, JsonElement? Details);

public sealed record DemoRecommendationDto(
    string Value, string Status, IReadOnlyList<string> Reasons, IReadOnlyList<string> Conditions);

public sealed record DemoSupplyRequirementDto(
    string Shortage, DateOnly? DeliveryDeadline);

public sealed record DemoCardDto(
    Guid Id, string Reason, string Role, string Question, bool CanDecide = false,
    DemoSupplyRequirementDto? Supply = null, bool RequiresComment = false);

public sealed record DemoRiskDecisionDto(string Reason, string Role, string Decision, string Comment);

public sealed record DemoArtifactDto(string Name, string Url);

public sealed record DemoRoleDto(
    string Role, string Status, JsonElement Result, IReadOnlyList<JsonElement> Evidence,
    string? Model, string? PromptVersion, string? Error);

public sealed record DemoQuestionDto(
    string QuestionId, string Audience, string? Role, string Question, string Reason, bool Answered,
    string? Answer = null, IReadOnlyList<JsonElement>? Evidence = null,
    IReadOnlyList<int>? Sources = null, string Status = "OPEN", string? ClosureReason = null,
    DemoQuestionSuggestionDto? Suggestion = null);

public sealed record DemoQuestionSuggestionDto(
    bool Available, string Answer, string? Origin = null, double? Confidence = null,
    IReadOnlyList<int>? SourceIds = null, IReadOnlyList<string>? Missing = null);

public sealed record DemoSuggestInput(string ActorRole);

public sealed record DemoReportDto(
    string Verdict, string Status, bool Preliminary, IReadOnlyList<JsonElement> PriceOptions,
    JsonElement? Estimate, IReadOnlyList<string> Reasons, IReadOnlyList<JsonElement> Risks,
    JsonElement? Position, IReadOnlyList<JsonElement> Sources);

public sealed record DemoAnswerInput(string QuestionId, string Answer, bool SkipForTest = false);

public sealed record DemoRetryInput(string Role);

public sealed record DemoRunDto(
    Guid Id,
    string Title,
    string Status,
    string Phase,
    Guid? TraceId,
    IReadOnlyList<DemoDocumentDto> Documents,
    IReadOnlyList<DemoMessageDto> Messages,
    DemoRecommendationDto? Recommendation,
    DemoCardDto? Card,
    IReadOnlyList<DemoArtifactDto> Artifacts,
    string? Error,
    IReadOnlyList<DemoRiskDecisionDto>? RiskDecisions = null,
    DemoExtractionDto? Extraction = null,
    DemoFacts? Facts = null,
    string? Context = null,
    bool CanReviewExtraction = false,
    bool IsRunning = false,
    string? LotId = null,
    IReadOnlyList<DemoRoleDto>? Roles = null,
    IReadOnlyList<DemoQuestionDto>? Questions = null,
    DemoReportDto? Report = null, bool CanSkipQuestions = false);
