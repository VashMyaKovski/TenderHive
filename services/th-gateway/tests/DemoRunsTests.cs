using System.Net;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Security.Cryptography;
using System.Text.Json;
using TenderHive.Contracts;
using TenderHive.Gateway.Services;

namespace TenderHive.Gateway.Tests;

public sealed class DemoRunsTests
{
    private static readonly UserContext Owner = new("specialist", AppRole.TenderSpecialist);
    private static readonly UserContext Reviewer = new("lawyer", AppRole.Lawyer);
    private static readonly UserContext Stranger = new("other-specialist", AppRole.TenderSpecialist);

    [Fact]
    public void Summary_pdf_is_an_allowed_artifact_name()
    {
        Assert.Equal("application/pdf", DemoWorkbenchClient.ArtifactContentType("offer-summary.pdf"));
        Assert.Null(DemoWorkbenchClient.ArtifactContentType("other.pdf"));
    }

    [Fact]
    public void Python_decimal_strings_deserialize_into_a_demo_run()
    {
        const string payload = """
            {
              "id": "20c2e075-cdf7-48dc-b19b-30eb144b7839",
              "title": "Fixture",
              "status": "WAITING_HUMAN",
              "phase": "awaiting_answers",
              "trace_id": "e54511fb-7d2d-5d34-a34c-548ec26738f6",
              "documents": [],
              "messages": [],
              "recommendation": null,
              "card": null,
              "artifacts": [],
              "error": null,
              "facts": {
                "quantity": "2",
                "offer_validity_workdays": 90,
                "unit_cost": "950.50",
                "offer_price": "2375",
                "available_quantity": "2",
                "penalty_daily_percent": "0.15",
                "delivery_deadline": "2026-12-04"
              },
              "questions": [
                {
                  "question_id": "335a8f13-93a4-5d70-9c56-353560116e39",
                  "audience": "SPECIALIST",
                  "role": "extraction",
                  "question": "Clarify scope",
                  "reason": "Ambiguous",
                  "sources": [1.0, 4.0],
                  "evidence": [],
                  "answered": false,
                  "status": "OPEN",
                  "closure_reason": null
                }
              ]
            }
            """;

        var run = JsonSerializer.Deserialize<DemoRunDto>(payload, JsonContract.Options);

        Assert.NotNull(run);
        Assert.Equal("WAITING_HUMAN", run.Status);
        Assert.Equal(2m, run.Facts!.Quantity);
        Assert.Equal(950.50m, run.Facts.UnitCost);
        Assert.Equal(0.15m, run.Facts.PenaltyDailyPercent);
        Assert.Equal<DateOnly?>(new DateOnly(2026, 12, 4), run.Facts.DeliveryDeadline);
        Assert.Equal(new[] { 1, 4 }, Assert.Single(run.Questions!).Sources);
        Assert.Null(Assert.Single(run.Questions!).Suggestion);
    }

    [Fact]
    public void Question_suggestion_deserializes_with_snake_case_fields()
    {
        const string payload = """
            {
              "question_id": "335a8f13-93a4-5d70-9c56-353560116e39",
              "audience": "SPECIALIST",
              "role": "extraction",
              "question": "Уточните количество",
              "reason": "Количество расходится",
              "answered": false,
              "status": "OPEN",
              "suggestion": {
                "available": true,
                "answer": "1 шт",
                "origin": "RULE",
                "confidence": 0.9,
                "source_ids": [1, 4],
                "missing": []
              }
            }
            """;

        var question = JsonSerializer.Deserialize<DemoQuestionDto>(payload, JsonContract.Options);

        Assert.NotNull(question?.Suggestion);
        Assert.True(question.Suggestion.Available);
        Assert.Equal("1 шт", question.Suggestion.Answer);
        Assert.Equal("RULE", question.Suggestion.Origin);
        Assert.Equal(0.9, question.Suggestion.Confidence);
        Assert.Equal(new[] { 1, 4 }, question.Suggestion.SourceIds);
    }

    [Fact]
    public async Task Only_owner_can_skip_a_question_when_test_skip_is_enabled()
    {
        using var fixture = new DemoFixture();
        var questionId = fixture.OpenQuestion();
        var input = new DemoAnswerInput(questionId, string.Empty, SkipForTest: true);
        var disabled = await Assert.ThrowsAsync<ApiException>(() => fixture.Runs.AnswerQuestionAsync(
            fixture.Run.Id, input, Owner, CancellationToken.None));
        Assert.Equal(403, disabled.StatusCode);
        fixture.EnableTestSkip();
        var reviewer = await Assert.ThrowsAsync<ApiException>(() => fixture.Runs.AnswerQuestionAsync(
            fixture.Run.Id, input, Reviewer, CancellationToken.None));
        Assert.Equal(403, reviewer.StatusCode);
        var updated = await fixture.Runs.AnswerQuestionAsync(fixture.Run.Id, input, Owner, CancellationToken.None);
        var question = Assert.Single(updated.Questions!);
        Assert.False(question.Answered);
        Assert.Equal("SKIPPED", question.Status);
    }

    [Fact]
    public async Task Assigned_question_is_visible_without_a_legacy_card_and_reviewer_retains_access()
    {
        using var fixture = new DemoFixture();
        var questionId = fixture.OpenQuestion();
        var run = await fixture.Runs.GetAsync(fixture.Run.Id, Reviewer, CancellationToken.None);
        Assert.Null(run.Card);
        Assert.Single(run.Questions!);
        Assert.Single(await fixture.Runs.ListAsync(Reviewer, CancellationToken.None));
        var wrongRole = await Assert.ThrowsAsync<ApiException>(() => fixture.Runs.AnswerQuestionAsync(
            run.Id, new DemoAnswerInput(questionId, "Confirmed"), Owner, CancellationToken.None));
        Assert.Equal(403, wrongRole.StatusCode);
        await fixture.Runs.AnswerQuestionAsync(run.Id, new DemoAnswerInput(questionId, "Confirmed"), Reviewer, CancellationToken.None);
        var restored = await fixture.BuildGateway().GetAsync(run.Id, Reviewer, CancellationToken.None);
        Assert.True(Assert.Single(restored.Questions!).Answered);
    }

    [Fact]
    public async Task Suggestion_uses_the_assigned_role_and_never_sends_an_answer()
    {
        using var fixture = new DemoFixture();
        var questionId = Guid.Parse(fixture.OpenQuestion());

        var wrongRole = await Assert.ThrowsAsync<ApiException>(() => fixture.Runs.SuggestAsync(
            fixture.Run.Id, questionId, Owner, CancellationToken.None));
        var suggestion = await fixture.Runs.SuggestAsync(
            fixture.Run.Id, questionId, Reviewer, CancellationToken.None);

        Assert.Equal(403, wrongRole.StatusCode);
        Assert.True(suggestion.Available);
        Assert.Equal("RULE", suggestion.Origin);
        Assert.Equal("Требуется дилерский договор.", suggestion.Answer);
        Assert.Equal(1, fixture.SuggestCount);
        Assert.Equal(0, fixture.AnswerCount);
        Assert.Equal(0, fixture.DecisionCount);
    }

    [Fact]
    public async Task Suggestion_is_rejected_for_a_closed_question()
    {
        using var fixture = new DemoFixture();
        var questionId = Guid.Parse(fixture.OpenQuestion());
        await fixture.Runs.AnswerQuestionAsync(
            fixture.Run.Id, new DemoAnswerInput(questionId.ToString(), "Confirmed"), Reviewer,
            CancellationToken.None);

        var conflict = await Assert.ThrowsAsync<ApiException>(() => fixture.Runs.SuggestAsync(
            fixture.Run.Id, questionId, Reviewer, CancellationToken.None));

        Assert.Equal(409, conflict.StatusCode);
        Assert.Equal(0, fixture.SuggestCount);
    }

    [Fact]
    public async Task Unavailable_model_gateway_is_reported_as_503_without_answering()
    {
        using var fixture = new DemoFixture { SuggestUnavailable = true };
        var questionId = Guid.Parse(fixture.OpenQuestion());

        var error = await Assert.ThrowsAsync<ApiException>(() => fixture.Runs.SuggestAsync(
            fixture.Run.Id, questionId, Reviewer, CancellationToken.None));

        Assert.Equal(503, error.StatusCode);
        Assert.Equal(0, fixture.AnswerCount);
    }

    [Fact]
    public async Task Only_owner_and_assigned_reviewer_can_read_an_open_run()
    {
        using var fixture = new DemoFixture();

        var ownerView = await fixture.Runs.GetAsync(fixture.Run.Id, Owner, CancellationToken.None);
        var reviewerView = await fixture.Runs.GetAsync(fixture.Run.Id, Reviewer, CancellationToken.None);
        var strangerError = await Assert.ThrowsAsync<ApiException>(
            () => fixture.Runs.GetAsync(fixture.Run.Id, Stranger, CancellationToken.None));
        var wrongRole = await Assert.ThrowsAsync<ApiException>(() => fixture.Runs.DecideAsync(
            fixture.Run.Id, new DemoDecisionInput(fixture.Run.Card!.Id, "APPROVED"), Owner, CancellationToken.None));

        Assert.False(ownerView.Card!.CanDecide);
        Assert.True(reviewerView.Card!.CanDecide);
        Assert.Equal(404, strangerError.StatusCode);
        Assert.Equal(403, wrongRole.StatusCode);
        Assert.Empty(await fixture.Runs.ListAsync(Stranger, CancellationToken.None));
        Assert.Equal(0, fixture.DecisionCount);
    }

    [Fact]
    public async Task Stale_and_repeated_decisions_conflict_and_only_one_reaches_workbench()
    {
        using var fixture = new DemoFixture();
        var decision = new DemoDecisionInput(fixture.Run.Card!.Id, "APPROVED");

        var stale = await Assert.ThrowsAsync<ApiException>(() => fixture.Runs.DecideAsync(
            fixture.Run.Id, decision with { CardId = Guid.NewGuid() }, Reviewer, CancellationToken.None));
        await fixture.Runs.DecideAsync(fixture.Run.Id, decision, Reviewer, CancellationToken.None);
        var duplicate = await Assert.ThrowsAsync<ApiException>(() => fixture.Runs.DecideAsync(
            fixture.Run.Id, decision, Reviewer, CancellationToken.None));

        Assert.Equal(409, stale.StatusCode);
        Assert.Equal(409, duplicate.StatusCode);
        Assert.Equal(1, fixture.DecisionCount);
        Assert.Null((await fixture.Runs.GetAsync(fixture.Run.Id, Reviewer, CancellationToken.None)).Card);
    }

    [Fact]
    public async Task Supply_approval_requires_the_assigned_role_and_passes_the_confirmation()
    {
        var deadline = new DateOnly(2026, 12, 10);
        using var fixture = new DemoFixture(new DemoCardDto(Guid.NewGuid(), "RESOURCE_GAP", "SUPPLY", "Supply?",
            Supply: new DemoSupplyRequirementDto("400", deadline)));
        var procurement = new UserContext("procurement", AppRole.Procurement);
        var approval = new DemoDecisionInput(fixture.Run.Card!.Id, "APPROVED");
        var confirmation = new DemoSupplyConfirmation(400, deadline.AddDays(-1), 150);

        var missing = await Assert.ThrowsAsync<ApiException>(() => fixture.Runs.DecideAsync(
            fixture.Run.Id, approval, procurement, CancellationToken.None));
        var wrongRole = await Assert.ThrowsAsync<ApiException>(() => fixture.Runs.DecideAsync(
            fixture.Run.Id, approval with { SupplyConfirmation = confirmation }, Owner, CancellationToken.None));
        Assert.Equal(422, missing.StatusCode);
        Assert.Equal(403, wrongRole.StatusCode);
        Assert.Equal(0, fixture.DecisionCount);

        await fixture.Runs.DecideAsync(fixture.Run.Id,
            approval with { SupplyConfirmation = confirmation }, procurement, CancellationToken.None);
        Assert.Equal(confirmation, fixture.SubmittedDecision?.SupplyConfirmation);
    }

    [Fact]
    public async Task Risk_approval_requires_and_passes_a_reason()
    {
        using var fixture = new DemoFixture(new DemoCardDto(Guid.NewGuid(), "PENALTY_ABOVE_THRESHOLD",
            "LAWYER", "Accept the risk?", RequiresComment: true));
        var approval = new DemoDecisionInput(fixture.Run.Card!.Id, "APPROVED");
        var missing = await Assert.ThrowsAsync<ApiException>(() => fixture.Runs.DecideAsync(
            fixture.Run.Id, approval, Reviewer, CancellationToken.None));
        Assert.Equal(422, missing.StatusCode);
        Assert.Equal(0, fixture.DecisionCount);

        await fixture.Runs.DecideAsync(fixture.Run.Id,
            approval with { Comment = "Accepted under the agreed penalty cap." }, Reviewer, CancellationToken.None);
        Assert.Equal("Accepted under the agreed penalty cap.", fixture.SubmittedDecision?.Comment);
    }

    [Fact]
    public async Task Only_done_runs_yield_the_original_files_to_the_owner()
    {
        using var fixture = new DemoFixture();
        var early = await Assert.ThrowsAsync<ApiException>(() => fixture.Runs.DownloadAsync(
            fixture.Run.Id, "offer.pdf", Owner, CancellationToken.None));
        Assert.Equal(404, early.StatusCode);
        Assert.Equal(0, fixture.DownloadCount);

        fixture.CompleteRun();
        var hidden = await Assert.ThrowsAsync<ApiException>(() => fixture.Runs.DownloadAsync(
            fixture.Run.Id, "offer.pdf", Reviewer, CancellationToken.None));
        Assert.Equal(404, hidden.StatusCode);
        Assert.Equal(0, fixture.DownloadCount);

        var run = await fixture.Runs.GetAsync(fixture.Run.Id, Owner, CancellationToken.None);
        Assert.Equal($"/api/demo/runs/{run.Id:D}/artifacts/offer.pdf", Assert.Single(run.Artifacts).Url);
        var file = await fixture.Runs.DownloadAsync(run.Id, "offer.pdf", Owner, CancellationToken.None);
        Assert.Equal(fixture.FileBytes, file.Bytes);
        Assert.Equal(Convert.ToHexStringLower(SHA256.HashData(fixture.FileBytes)), file.Sha256);

        fixture.SendInvalidHash = true;
        var badHash = await Assert.ThrowsAsync<ApiException>(() => fixture.Runs.DownloadAsync(
            fixture.Run.Id, "offer.pdf", Owner, CancellationToken.None));
        Assert.Equal(502, badHash.StatusCode);
    }

    [Fact]
    public async Task Missing_workbench_run_is_expired_only_for_accounts_with_a_grant()
    {
        using var fixture = new DemoFixture { RunExpired = true };

        var expired = await Assert.ThrowsAsync<ApiException>(
            () => fixture.Runs.GetAsync(fixture.Run.Id, Owner, CancellationToken.None));
        var unknown = await Assert.ThrowsAsync<ApiException>(
            () => fixture.Runs.GetAsync(fixture.Run.Id, Stranger, CancellationToken.None));

        Assert.Equal(410, expired.StatusCode);
        Assert.Equal(404, unknown.StatusCode);
        Assert.Empty(await fixture.Runs.ListAsync(Owner, CancellationToken.None));
    }

    [Fact]
    public async Task Gateway_restart_retains_owner_and_reviewers_for_live_workbench_runs()
    {
        using var fixture = new DemoFixture();
        var decision = new DemoDecisionInput(fixture.Run.Card!.Id, "APPROVED");
        await fixture.Runs.DecideAsync(fixture.Run.Id, decision, Reviewer, CancellationToken.None);

        var restartedGateway = fixture.BuildGateway();
        Assert.Equal(fixture.Run.Id, (await restartedGateway.GetAsync(
            fixture.Run.Id, Owner, CancellationToken.None)).Id);
        Assert.Equal(fixture.Run.Id, (await restartedGateway.GetAsync(
            fixture.Run.Id, Reviewer, CancellationToken.None)).Id);
        var unknown = await Assert.ThrowsAsync<ApiException>(
            () => restartedGateway.GetAsync(fixture.Run.Id, Stranger, CancellationToken.None));
        Assert.Equal(404, unknown.StatusCode);
    }

    private sealed class DemoFixture : HttpMessageHandler
    {
        private readonly HttpClient _http;
        private readonly DirectoryInfo _temp = Directory.CreateTempSubdirectory();
        private string _grantsFile => Path.Combine(_temp.FullName, "grants.json");
        public DemoRuns Runs { get; }
        public DemoRunDto Run { get; private set; }
        public byte[] FileBytes { get; } = "%PDF-test"u8.ToArray();
        public bool SendInvalidHash { get; set; }
        public bool RunExpired { get; init; }
        public bool SuggestUnavailable { get; init; }
        public int DecisionCount { get; private set; }
        public int DownloadCount { get; private set; }
        public int AnswerCount { get; private set; }
        public int SuggestCount { get; private set; }
        public DemoDecisionInput? SubmittedDecision { get; private set; }

        public DemoFixture(DemoCardDto? card = null)
        {
            Run = new DemoRunDto(Guid.NewGuid(), "Fixture", "WAITING_HUMAN", "waiting",
                Guid.NewGuid(), [], [], null, card ?? new DemoCardDto(Guid.NewGuid(), "review", "LAWYER", "Approve?"),
                [new DemoArtifactDto("offer.pdf", "/internal/file")], null);
            var registry = new DemoRunRegistry(_grantsFile);
            registry.Add(Run.Id, Owner);
            _http = new HttpClient(this, disposeHandler: false) { BaseAddress = new Uri("http://workbench.test") };
            Runs = new DemoRuns(new DemoWorkbenchClient(_http), registry);
        }

        public DemoRuns BuildGateway() => new(new DemoWorkbenchClient(_http), new DemoRunRegistry(_grantsFile));

        public void CompleteRun() => Run = Run with { Card = null, Status = "DONE", Phase = "done" };
        public void EnableTestSkip() => Run = Run with { CanSkipQuestions = true };

        public string OpenQuestion()
        {
            var id = Guid.NewGuid().ToString();
            Run = Run with { Card = null, Phase = "awaiting_answers", Questions = [
                new DemoQuestionDto(id, "LAWYER", "legal", "Clarify payment", "Conflicting dates", false)
            ] };
            return id;
        }

        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken ct)
        {
            var path = request.RequestUri!.AbsolutePath;
            if (RunExpired)
            {
                return new HttpResponseMessage(HttpStatusCode.NotFound);
            }

            if (path == $"/api/workbench/runs/{Run.Id:D}/decision")
            {
                var sent = await request.Content!.ReadFromJsonAsync<DemoDecisionInput>(JsonContract.Options, ct);
                Assert.Equal(Run.Card?.Id, sent?.CardId);
                SubmittedDecision = sent;
                DecisionCount++;
                Run = Run with { Card = null, Phase = "running" };
            }
            else if (path == $"/api/workbench/runs/{Run.Id:D}/questions/answer")
            {
                var answer = await request.Content!.ReadFromJsonAsync<DemoAnswerInput>(JsonContract.Options, ct);
                Assert.Equal(Assert.Single(Run.Questions!).QuestionId, answer!.QuestionId);
                AnswerCount++;
                Run = Run with { Questions = Run.Questions!.Select(question => question with {
                    Answered = !answer.SkipForTest, Answer = answer.SkipForTest ? null : answer.Answer,
                    Status = answer.SkipForTest ? "SKIPPED" : "ANSWERED"
                }).ToArray() };
            }
            else if (Run.Questions is { Count: > 0 } questions &&
                     path == $"/api/workbench/runs/{Run.Id:D}/questions/{questions[0].QuestionId}/suggest")
            {
                var input = await request.Content!.ReadFromJsonAsync<DemoSuggestInput>(JsonContract.Options, ct);
                Assert.Equal("LAWYER", input!.ActorRole);
                SuggestCount++;
                if (SuggestUnavailable)
                {
                    return new HttpResponseMessage(HttpStatusCode.ServiceUnavailable);
                }
                var suggestion = new DemoQuestionSuggestionDto(
                    true, "Требуется дилерский договор.", "RULE", 0.9, [1], []);
                return new HttpResponseMessage(HttpStatusCode.OK)
                {
                    Content = JsonContent.Create(suggestion, options: JsonContract.Options)
                };
            }
            else if (path == $"/api/workbench/runs/{Run.Id:D}/artifacts/offer.pdf")
            {
                DownloadCount++;
                var file = new ByteArrayContent(FileBytes);
                file.Headers.ContentType = new MediaTypeHeaderValue("application/pdf");
                var response = new HttpResponseMessage(HttpStatusCode.OK) { Content = file };
                response.Headers.Add("X-Artifact-SHA256", SendInvalidHash
                    ? new string('0', 64)
                    : Convert.ToHexStringLower(SHA256.HashData(FileBytes)));
                return response;
            }
            else
            {
                Assert.Equal($"/api/workbench/runs/{Run.Id:D}", path);
            }

            return new HttpResponseMessage(HttpStatusCode.OK)
            {
                Content = JsonContent.Create(Run, options: JsonContract.Options)
            };
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                _http.Dispose();
                _temp.Delete(recursive: true);
            }
            base.Dispose(disposing);
        }
    }
}
