using TenderHive.Contracts;

namespace TenderHive.Gateway.Services;

public sealed class DemoRuns(DemoWorkbenchClient workbench, DemoRunRegistry registry)
{
    public async Task<DemoRunDto> StartAsync(DemoRunInput input, UserContext actor, CancellationToken ct)
    {
        if (actor.Role is not (AppRole.TenderSpecialist or AppRole.Procurement or AppRole.DepartmentHead))
        {
            throw new ApiException(403, "Эта роль не может запускать анализ.");
        }

        var run = await workbench.StartAsync(input, ct);
        registry.Add(run.Id, actor);
        return Present(run, actor, owner: true);
    }

    public async Task<IReadOnlyList<DemoRunDto>> ListAsync(UserContext actor, CancellationToken ct)
    {
        var result = new List<DemoRunDto>();
        foreach (var (id, access) in registry.Latest())
        {
            var run = await workbench.GetAsync(id, ct);
            if (run is not null && CanRead(run, access, actor))
            {
                result.Add(Present(run, actor, access.IsOwner(actor)));
            }
        }
        return result;
    }

    public async Task<DemoRunDto> GetAsync(Guid id, UserContext actor, CancellationToken ct)
    {
        var access = Find(id);
        var run = await GetVisibleAsync(id, access, actor, ct);
        return Present(run, actor, access.IsOwner(actor));
    }

    public async Task<DemoRunDto> DecideAsync(Guid id, DemoDecisionInput input, UserContext actor, CancellationToken ct)
    {
        if (input.Decision is not ("APPROVED" or "REJECTED") || input.CardId == Guid.Empty ||
            input.Comment?.Length > 1000 ||
            (input.Decision == "REJECTED" && string.IsNullOrWhiteSpace(input.Comment)))
        {
            throw new ApiException(422, "Укажите карточку, решение и причину отклонения.");
        }

        var access = Find(id);
        await access.Decisions.WaitAsync(ct);
        try
        {
            var run = await GetVisibleAsync(id, access, actor, ct);
            if (run.Card is null || run.Card.Id != input.CardId)
            {
                throw new ApiException(409, "Карточка уже изменилась или закрыта.");
            }
            if (!CanDecide(run.Card, actor))
            {
                throw new ApiException(403, "Эта карточка назначена другой роли.");
            }

            ValidateReview(run.Card, input);
            var result = await workbench.DecideAsync(id, input with { Comment = input.Comment ?? "" }, ct);
            registry.RecordReviewer(id, actor);
            return Present(result, actor, access.IsOwner(actor));
        }
        finally
        {
            access.Decisions.Release();
        }
    }

    private static void ValidateReview(DemoCardDto card, DemoDecisionInput input)
    {
        if (card.RequiresComment && string.IsNullOrWhiteSpace(input.Comment))
        {
            throw new ApiException(422, "Укажите обоснование согласования.");
        }

        if (card.Reason == "RESOURCE_GAP" && input.Decision == "APPROVED")
        {
            if (card.Supply?.DeliveryDeadline is null)
            {
                throw new ApiException(422, "Срок поставки не указан в исходных данных.");
            }

            if (input.SupplyConfirmation is not { Quantity: > 0, AdditionalCost: >= 0 } confirmation ||
                confirmation.DeliveryDate == default)
            {
                throw new ApiException(422, "Укажите объём, дату и дополнительные затраты на поставку.");
            }
        }
        else if (input.SupplyConfirmation is not null)
        {
            throw new ApiException(422, "Подтверждение поставки относится к карточке дефицита.");
        }
    }

    public async Task<DemoDownload> DownloadAsync(Guid id, string name, UserContext actor, CancellationToken ct)
    {
        var access = Find(id);
        if (!access.IsOwner(actor))
        {
            throw new ApiException(404, "Файл комплекта не найден.");
        }
        var run = await GetVisibleAsync(id, access, actor, ct);
        if (run.Status != "DONE" || run.Phase is not ("done" or "awaiting_answers" or "incomplete") ||
            DemoWorkbenchClient.ArtifactContentType(name) is null ||
            !run.Artifacts.Any(artifact => artifact.Name == name))
        {
            throw new ApiException(404, "Файл комплекта пока недоступен.");
        }
        return await workbench.DownloadAsync(id, name, ct);
    }

    public async Task<DemoRunDto> ConfirmExtractionAsync(
        Guid id, DemoExtractionConfirmation input, UserContext actor, CancellationToken ct)
    {
        RequireExtractionOwner(id, actor);
        return Present(await workbench.ConfirmExtractionAsync(id, input, ct), actor, owner: true);
    }

    public async Task<DemoRunDto> AnswerQuestionAsync(Guid id, DemoAnswerInput input, UserContext actor, CancellationToken ct)
    {
        var access = Find(id);
        var run = await GetVisibleAsync(id, access, actor, ct);
        var question = run.Questions?.FirstOrDefault(item => item.QuestionId == input.QuestionId)
            ?? throw new ApiException(404, "Вопрос не найден.");
        var allowed = input.SkipForTest ? access.IsOwner(actor) && run.CanSkipQuestions : CanAnswer(question, actor);
        if (!allowed)
        {
            throw new ApiException(403, "Ответ на этот вопрос назначен другой роли.");
        }
        if ((!input.SkipForTest && string.IsNullOrWhiteSpace(input.Answer)) || (input.SkipForTest && !string.IsNullOrWhiteSpace(input.Answer)))
        {
            throw new ApiException(422, "Укажите ответ на вопрос.");
        }
        var updated = await workbench.AnswerQuestionAsync(id, input, ct);
        registry.RecordReviewer(id, actor);
        return Present(updated, actor, access.IsOwner(actor));
    }

    public async Task<DemoQuestionSuggestionDto> SuggestAsync(
        Guid id, Guid questionId, UserContext actor, CancellationToken ct)
    {
        var access = Find(id);
        var run = await GetVisibleAsync(id, access, actor, ct);
        var question = run.Questions?.FirstOrDefault(item =>
            string.Equals(item.QuestionId, questionId.ToString(), StringComparison.OrdinalIgnoreCase))
            ?? throw new ApiException(404, "Вопрос не найден.");
        if (!CanAnswer(question, actor))
        {
            throw new ApiException(403, "Подсказка назначена другой роли.");
        }
        if (question.Status != "OPEN")
        {
            throw new ApiException(409, "Вопрос уже закрыт или отложен.");
        }
        return await workbench.SuggestQuestionAsync(
            id, questionId, question.Audience == "LAWYER" ? "LAWYER" : "SPECIALIST", ct);
    }

    public async Task<DemoRunDto> RetryRoleAsync(Guid id, DemoRetryInput input, UserContext actor, CancellationToken ct)
    {
        var access = Find(id);
        if (!access.IsOwner(actor))
        {
            throw new ApiException(404, "Прогон не найден.");
        }
        return Present(await workbench.RetryRoleAsync(id, input, ct), actor, owner: true);
    }

    public async Task<DemoRunDto> RetryExtractionAsync(Guid id, UserContext actor, CancellationToken ct)
    {
        RequireExtractionOwner(id, actor);
        return Present(await workbench.RetryExtractionAsync(id, ct), actor, owner: true);
    }

    private void RequireExtractionOwner(Guid id, UserContext actor)
    {
        if (!Find(id).IsOwner(actor))
        {
            throw new ApiException(404, "Прогон не найден.");
        }
    }

    private DemoRunAccess Find(Guid id) => registry.Find(id)
        ?? throw new ApiException(404, "Прогон не найден.");

    private async Task<DemoRunDto> GetVisibleAsync(Guid id, DemoRunAccess access, UserContext actor, CancellationToken ct)
    {
        var run = await workbench.GetAsync(id, ct);
        if (run is null && access.CanReadWithoutOpenCard(actor))
        {
            throw new ApiException(410, "Прогон истёк. Запустите анализ снова.");
        }
        if (run is null || !CanRead(run, access, actor))
        {
            throw new ApiException(404, "Прогон не найден.");
        }
        return run;
    }

    private static bool CanRead(DemoRunDto run, DemoRunAccess access, UserContext actor) =>
        access.CanReadWithoutOpenCard(actor) || CanDecide(run.Card, actor) ||
        run.Questions?.Any(question => !question.Answered && question.Status == "OPEN" && (question.Audience switch
        {
            "LAWYER" => actor.Role == AppRole.Lawyer,
            "SPECIALIST" => actor.Role is AppRole.TenderSpecialist or AppRole.Procurement or AppRole.DepartmentHead,
            _ => false
        })) == true;

    private static bool CanDecide(DemoCardDto? card, UserContext actor) =>
        card?.Role switch
        {
            "TENDER_SPECIALIST" => actor.Role == AppRole.TenderSpecialist,
            "SUPPLY" => actor.Role == AppRole.Procurement,
            "LAWYER" => actor.Role == AppRole.Lawyer,
            "DIVISION_HEAD" => actor.Role == AppRole.DepartmentHead,
            _ => false
        };

    private static bool CanAnswer(DemoQuestionDto question, UserContext actor) =>
        question.Audience switch
        {
            "LAWYER" => actor.Role == AppRole.Lawyer,
            "SPECIALIST" => actor.Role is AppRole.TenderSpecialist or AppRole.Procurement or AppRole.DepartmentHead,
            _ => false
        };

    private static DemoRunDto Present(DemoRunDto run, UserContext actor, bool owner) => run with
    {
        Card = run.Card is null ? null : run.Card with { CanDecide = CanDecide(run.Card, actor) },
        CanReviewExtraction = owner,
        Artifacts = owner && run.Status == "DONE" && run.Phase is "done" or "awaiting_answers" or "incomplete"
            ? run.Artifacts.Where(file => DemoWorkbenchClient.ArtifactContentType(file.Name) is not null)
                .Select(file => file with { Url = $"/api/demo/runs/{run.Id:D}/artifacts/{file.Name}" }).ToArray()
            : []
    };
}
