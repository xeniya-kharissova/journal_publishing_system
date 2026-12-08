"""Pure-Python TF-IDF auto-matching engine for journals, editors, reviewers, and 3-rule COI checks."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.adapters.similarity import (
    build_tfidf_vector,
    clamp_similarity_percentage,
    compute_idf,
    cosine_similarity,
    tokenize_words,
)
from app.core.errors import ForbiddenError
from app.models.journal import Journal, JournalMembership, JournalRole
from app.models.manuscript import Manuscript, ManuscriptAuthor, ManuscriptStatus
from app.models.review import Review, ReviewInvitation, ReviewInvitationStatus
from app.models.user import User
from app.schemas.matching import (
    CandidateRecommendationItem,
    CoiFlag,
    JournalRecommendationItem,
    JournalRecommendationRequest,
)
from app.services import manuscript_service

_INACTIVE_EDIT_STATUSES: frozenset[str] = frozenset(
    {
        ManuscriptStatus.DRAFT.value,
        ManuscriptStatus.PUBLISHED.value,
        ManuscriptStatus.REJECTED.value,
        ManuscriptStatus.WITHDRAWN.value,
    }
)


def _normalize_affiliation(value: str | None) -> str | None:
    if not value:
        return None
    normalized = " ".join(value.strip().lower().split())
    return normalized or None


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _match_keywords_against_text(
    candidate_keywords: Sequence[str],
    query_text_lower: str,
    query_tokens: set[str],
) -> list[str]:
    """Return canonical keywords from candidate_keywords that match the query text or token set."""
    matched: list[str] = []
    seen: set[str] = set()
    for raw_kw in candidate_keywords:
        kw = raw_kw.strip()
        if not kw:
            continue
        key = kw.lower()
        if key in seen:
            continue
        kw_tokens = set(tokenize_words(kw, remove_stopwords=True))
        if key in query_text_lower or (kw_tokens and kw_tokens.issubset(query_tokens)):
            seen.add(key)
            matched.append(kw)
    return matched


def recommend_journals(
    db: Session,
    *,
    payload: JournalRecommendationRequest,
) -> list[JournalRecommendationItem]:
    """Rank active journals by TF-IDF cosine similarity + scope keyword overlap."""
    active_journals = list(
        db.scalars(
            select(Journal)
            .where(Journal.is_active.is_(True))
            .order_by(Journal.id.asc())
        ).all()
    )
    if not active_journals:
        return []

    query_text = " ".join(
        part
        for part in (
            payload.title,
            payload.abstract,
            " ".join(payload.keywords),
        )
        if part
    )
    query_text_lower = query_text.lower()
    query_tokens = tokenize_words(query_text, remove_stopwords=True)
    query_token_set = set(query_tokens)

    journal_token_lists: list[list[str]] = []
    for journal in active_journals:
        scope_joined = " ".join(journal.scope_keywords or [])
        # Repeat scope keywords once so explicit scope terms carry clear topical weight.
        journal_doc = " ".join(
            part
            for part in (
                journal.title,
                journal.description or "",
                scope_joined,
                scope_joined,
            )
            if part
        )
        journal_token_lists.append(tokenize_words(journal_doc, remove_stopwords=True))

    idf = compute_idf([query_tokens, *journal_token_lists])
    query_vec = build_tfidf_vector(query_tokens, idf)

    results: list[JournalRecommendationItem] = []
    for journal, j_tokens in zip(active_journals, journal_token_lists, strict=True):
        j_vec = build_tfidf_vector(j_tokens, idf)
        tfidf_cosine = cosine_similarity(query_vec, j_vec)

        scope_keywords = journal.scope_keywords or []
        matched_keywords = _match_keywords_against_text(
            scope_keywords,
            query_text_lower,
            query_token_set,
        )
        if scope_keywords:
            keyword_overlap = len(matched_keywords) / len(scope_keywords)
            combined_score = (0.7 * tfidf_cosine) + (0.3 * keyword_overlap)
        else:
            combined_score = tfidf_cosine

        similarity_percent = clamp_similarity_percentage(combined_score * 100.0)

        if matched_keywords:
            preview = ", ".join(matched_keywords[:5])
            explanation = (
                f"Matched {len(matched_keywords)} scope keyword(s) ({preview}) "
                f"with {similarity_percent:.1f}% overall topical match."
            )
        else:
            explanation = (
                f"TF-IDF topical similarity of {similarity_percent:.1f}% against journal title "
                f"and scope description."
            )

        results.append(
            JournalRecommendationItem(
                journal_id=journal.id,
                slug=journal.slug,
                title=journal.title,
                similarity_percent=similarity_percent,
                matched_keywords=matched_keywords,
                explanation=explanation,
            )
        )

    results.sort(key=lambda item: (-item.similarity_percent, item.journal_id))
    return results


def evaluate_coi_for_candidates(
    db: Session,
    *,
    manuscript: Manuscript,
    candidates: Sequence[User],
) -> dict[int, list[CoiFlag]]:
    """Evaluate all 3 deterministic COI rules for a batch of candidate users against a manuscript."""
    if not candidates:
        return {}

    submitter = manuscript.submitter or db.get(User, manuscript.submitter_id)
    author_user_ids: set[int] = {manuscript.submitter_id}
    author_emails: set[str] = set()
    author_affiliations: set[str] = set()

    if submitter is not None:
        author_emails.add(submitter.email.strip().lower())
        norm_sub_aff = _normalize_affiliation(submitter.affiliation)
        if norm_sub_aff:
            author_affiliations.add(norm_sub_aff)

    linked_coauthor_ids = {
        ca.user_id
        for ca in manuscript.co_authors
        if ca.user_id is not None and not ca.affiliation
    }
    linked_users_by_id: dict[int, User] = {}
    if linked_coauthor_ids:
        linked_users_by_id = {
            u.id: u
            for u in db.scalars(select(User).where(User.id.in_(linked_coauthor_ids))).all()
        }

    for ca in manuscript.co_authors:
        if ca.user_id is not None:
            author_user_ids.add(ca.user_id)
        if ca.email and ca.email.strip():
            author_emails.add(ca.email.strip().lower())
        norm_ca_aff = _normalize_affiliation(ca.affiliation)
        if norm_ca_aff:
            author_affiliations.add(norm_ca_aff)
        elif ca.user_id is not None and ca.user_id in linked_users_by_id:
            norm_linked = _normalize_affiliation(linked_users_by_id[ca.user_id].affiliation)
            if norm_linked:
                author_affiliations.add(norm_linked)

    # Rule 3 data: find all other manuscripts where any target author participated,
    # along with all authors on each of those manuscripts.
    prior_ms_query = (
        select(Manuscript)
        .options(
            selectinload(Manuscript.co_authors),
            selectinload(Manuscript.submitter),
        )
        .where(Manuscript.id != manuscript.id)
    )
    author_conditions = [Manuscript.submitter_id.in_(author_user_ids)]
    if author_emails:
        author_conditions.append(
            Manuscript.id.in_(
                select(ManuscriptAuthor.manuscript_id).where(
                    or_(
                        ManuscriptAuthor.user_id.in_(author_user_ids),
                        func.lower(ManuscriptAuthor.email).in_(author_emails),
                    )
                )
            )
        )
    else:
        author_conditions.append(
            Manuscript.id.in_(
                select(ManuscriptAuthor.manuscript_id).where(
                    ManuscriptAuthor.user_id.in_(author_user_ids)
                )
            )
        )
    other_manuscripts = list(db.scalars(prior_ms_query.where(or_(*author_conditions))).all())

    # For each candidate, check whether they co-authored an earlier manuscript with at least
    # one *other* author of the target manuscript (avoiding false prior_coauthorship on solo papers).
    other_ms_participants: list[tuple[set[int], set[str]]] = []
    for other_ms in other_manuscripts:
        uids: set[int] = {other_ms.submitter_id}
        emails_set: set[str] = set()
        if other_ms.submitter is not None:
            emails_set.add(other_ms.submitter.email.strip().lower())
        for ca in other_ms.co_authors:
            if ca.user_id is not None:
                uids.add(ca.user_id)
            if ca.email and ca.email.strip():
                emails_set.add(ca.email.strip().lower())
        other_ms_participants.append((uids, emails_set))

    coi_map: dict[int, list[CoiFlag]] = {}
    for candidate in candidates:
        flags: list[CoiFlag] = []
        cand_email = candidate.email.strip().lower()

        # Rule 1: self_author_or_coauthor
        if candidate.id in author_user_ids or cand_email in author_emails:
            flags.append(CoiFlag.SELF_AUTHOR_OR_COAUTHOR)

        # Rule 2: shared_affiliation
        cand_aff = _normalize_affiliation(candidate.affiliation)
        if cand_aff and cand_aff in author_affiliations:
            flags.append(CoiFlag.SHARED_AFFILIATION)

        # Rule 3: prior_coauthorship
        other_target_uids = author_user_ids - {candidate.id}
        other_target_emails = author_emails - {cand_email}
        has_prior_coauthorship = False
        for uids, emails_set in other_ms_participants:
            candidate_on_other = (candidate.id in uids) or (cand_email in emails_set)
            if not candidate_on_other:
                continue
            target_author_on_other = bool(
                uids.intersection(other_target_uids)
                or emails_set.intersection(other_target_emails)
            )
            if target_author_on_other:
                has_prior_coauthorship = True
                break
        if has_prior_coauthorship:
            flags.append(CoiFlag.PRIOR_COAUTHORSHIP)

        coi_map[candidate.id] = flags

    return coi_map


def _compute_reliability_metrics(
    db: Session,
    *,
    user_ids: Sequence[int],
) -> dict[int, tuple[float | None, float | None]]:
    """Compute historical avg_response_days and completion_rate per user from ReviewInvitation."""
    if not user_ids:
        return {}

    invitations = list(
        db.scalars(
            select(ReviewInvitation).where(ReviewInvitation.reviewer_id.in_(user_ids))
        ).all()
    )
    by_user: dict[int, list[ReviewInvitation]] = defaultdict(list)
    for inv in invitations:
        by_user[inv.reviewer_id].append(inv)

    metrics: dict[int, tuple[float | None, float | None]] = {}
    for uid in user_ids:
        user_invs = by_user.get(uid, [])
        if not user_invs:
            metrics[uid] = (None, None)
            continue

        deltas: list[float] = []
        completed = 0
        tracked = 0
        for inv in user_invs:
            if inv.responded_at is not None and inv.created_at is not None:
                delta_days = (
                    _ensure_utc(inv.responded_at) - _ensure_utc(inv.created_at)
                ).total_seconds() / 86400.0
                deltas.append(max(0.0, delta_days))
            if inv.status == ReviewInvitationStatus.COMPLETED.value:
                completed += 1
                tracked += 1
            elif inv.status in {
                ReviewInvitationStatus.ACCEPTED.value,
                ReviewInvitationStatus.DECLINED.value,
                ReviewInvitationStatus.EXPIRED.value,
            }:
                tracked += 1

        avg_days = round(sum(deltas) / len(deltas), 2) if deltas else None
        completion_rate = round(completed / tracked, 4) if tracked > 0 else None
        metrics[uid] = (avg_days, completion_rate)

    return metrics


def _build_manuscript_text(manuscript: Manuscript) -> str:
    return " ".join(
        part
        for part in (
            manuscript.title,
            manuscript.abstract,
            " ".join(manuscript.keywords or []),
            manuscript.subject_area or "",
        )
        if part
    )


def _compute_workload_score(
    *,
    active_load: int,
    max_active_load: int,
    annual_load: int,
    annual_quota: int,
) -> float:
    active_ratio = (
        1.0 if max_active_load <= 0 else min(1.0, active_load / float(max_active_load))
    )
    annual_ratio = (
        1.0 if annual_quota <= 0 else min(1.0, annual_load / float(annual_quota))
    )
    score = 1.0 - ((0.7 * active_ratio) + (0.3 * annual_ratio))
    return round(max(0.0, min(1.0, score)), 4)


def _load_authored_manuscripts_by_user(
    db: Session,
    *,
    user_ids: Sequence[int],
    user_emails_to_id: dict[str, int],
    exclude_manuscript_id: int,
) -> dict[int, list[Manuscript]]:
    """Load past manuscripts authored or co-authored by candidate users."""
    if not user_ids:
        return {}

    authored_by_user: dict[int, dict[int, Manuscript]] = defaultdict(dict)
    submitted_ms = list(
        db.scalars(
            select(Manuscript).where(
                Manuscript.submitter_id.in_(user_ids),
                Manuscript.id != exclude_manuscript_id,
            )
        ).all()
    )
    for ms in submitted_ms:
        authored_by_user[ms.submitter_id][ms.id] = ms

    coauthor_rows = list(
        db.scalars(
            select(ManuscriptAuthor)
            .options(selectinload(ManuscriptAuthor.manuscript))
            .where(
                ManuscriptAuthor.manuscript_id != exclude_manuscript_id,
                or_(
                    ManuscriptAuthor.user_id.in_(user_ids),
                    func.lower(ManuscriptAuthor.email).in_(list(user_emails_to_id.keys())),
                ),
            )
        ).all()
    )
    for ca in coauthor_rows:
        if ca.manuscript is None:
            continue
        if ca.user_id is not None and ca.user_id in user_ids:
            authored_by_user[ca.user_id][ca.manuscript.id] = ca.manuscript
        email_uid = user_emails_to_id.get((ca.email or "").strip().lower())
        if email_uid is not None:
            authored_by_user[email_uid][ca.manuscript.id] = ca.manuscript

    return {uid: list(ms_map.values()) for uid, ms_map in authored_by_user.items()}


def _rank_candidates(
    *,
    manuscript: Manuscript,
    candidates: Sequence[User],
    candidate_profile_texts: dict[int, str],
    active_loads: dict[int, int],
    max_active_loads: dict[int, int],
    annual_loads: dict[int, int],
    annual_quotas: dict[int, int],
    capacity_reason_key: str,
    annual_reason_key: str,
    coi_map: dict[int, list[CoiFlag]],
    reliability_map: dict[int, tuple[float | None, float | None]],
    include_conflicted: bool,
) -> list[CandidateRecommendationItem]:
    """Compute TF-IDF similarity, workload scores, eligibility, and ranked response items."""
    if not candidates:
        return []

    ms_text = _build_manuscript_text(manuscript)
    ms_text_lower = ms_text.lower()
    ms_tokens = tokenize_words(ms_text, remove_stopwords=True)
    ms_token_set = set(ms_tokens)

    cand_token_lists: list[list[str]] = [
        tokenize_words(candidate_profile_texts.get(c.id, ""), remove_stopwords=True)
        for c in candidates
    ]
    idf = compute_idf([ms_tokens, *cand_token_lists])
    ms_vec = build_tfidf_vector(ms_tokens, idf)

    items: list[CandidateRecommendationItem] = []
    for cand, cand_tokens in zip(candidates, cand_token_lists, strict=True):
        cand_vec = build_tfidf_vector(cand_tokens, idf)
        tfidf_cosine = cosine_similarity(ms_vec, cand_vec)

        expertise = cand.expertise_keywords or []
        matched_keywords = _match_keywords_against_text(
            expertise,
            ms_text_lower,
            ms_token_set,
        )
        if expertise:
            kw_overlap = len(matched_keywords) / len(expertise)
            topic_similarity = round(
                max(0.0, min(1.0, (0.7 * tfidf_cosine) + (0.3 * kw_overlap))),
                4,
            )
        else:
            topic_similarity = round(max(0.0, min(1.0, tfidf_cosine)), 4)

        active_load = active_loads.get(cand.id, 0)
        max_active = max_active_loads[cand.id]
        annual_load = annual_loads.get(cand.id, 0)
        annual_quota = annual_quotas[cand.id]
        quota_remaining = max(0, annual_quota - annual_load)

        workload_score = _compute_workload_score(
            active_load=active_load,
            max_active_load=max_active,
            annual_load=annual_load,
            annual_quota=annual_quota,
        )
        final_score = round((0.7 * topic_similarity) + (0.3 * workload_score), 4)

        coi_flags = coi_map.get(cand.id, [])
        disqualification_reasons: list[str] = [f"coi:{flag.value}" for flag in coi_flags]
        if not cand.is_available:
            disqualification_reasons.append("unavailable")
        if active_load >= max_active:
            disqualification_reasons.append(capacity_reason_key)
        if annual_load >= annual_quota:
            disqualification_reasons.append(annual_reason_key)

        is_eligible = len(coi_flags) == 0 and len(disqualification_reasons) == 0
        if not include_conflicted and not is_eligible:
            continue

        avg_response_days, completion_rate = reliability_map.get(cand.id, (None, None))

        explanation_parts: list[str] = []
        if matched_keywords:
            explanation_parts.append(
                f"Matched expertise keywords: {', '.join(matched_keywords[:5])}."
            )
        else:
            explanation_parts.append(
                f"Topical TF-IDF similarity score {topic_similarity:.2f}."
            )
        explanation_parts.append(
            f"Active load {active_load}/{max_active}, annual quota remaining {quota_remaining}/{annual_quota}."
        )
        if not is_eligible:
            explanation_parts.append(
                f"Disqualified: {', '.join(disqualification_reasons)}."
            )

        items.append(
            CandidateRecommendationItem(
                user_id=cand.id,
                full_name=cand.full_name,
                email=cand.email,
                affiliation=cand.affiliation,
                expertise_keywords=list(expertise),
                is_available=cand.is_available,
                is_eligible=is_eligible,
                active_load=active_load,
                max_active_load=max_active,
                annual_load=annual_load,
                annual_quota=annual_quota,
                quota_remaining=quota_remaining,
                topic_similarity_score=topic_similarity,
                workload_score=workload_score,
                final_score=final_score,
                matched_keywords=matched_keywords,
                avg_response_days=avg_response_days,
                completion_rate=completion_rate,
                coi_flags=coi_flags,
                disqualification_reasons=disqualification_reasons,
                explanation=" ".join(explanation_parts),
            )
        )

    items.sort(
        key=lambda item: (
            not item.is_eligible,
            -item.final_score,
            -item.topic_similarity_score,
            -item.workload_score,
            item.user_id,
        )
    )
    return items


def rank_editor_candidates(
    db: Session,
    *,
    manuscript: Manuscript,
    include_conflicted: bool = False,
) -> list[CandidateRecommendationItem]:
    """Rank active journal handling_editor candidates for a manuscript without HTTP RBAC checks."""
    candidates = list(
        db.scalars(
            select(User)
            .join(JournalMembership, JournalMembership.user_id == User.id)
            .where(
                JournalMembership.journal_id == manuscript.journal_id,
                JournalMembership.role == JournalRole.HANDLING_EDITOR.value,
                User.is_active.is_(True),
            )
            .order_by(User.id.asc())
        ).all()
    )
    if not candidates:
        return []

    candidate_ids = [c.id for c in candidates]
    email_to_id = {c.email.strip().lower(): c.id for c in candidates}
    year_start = datetime(datetime.now(UTC).year, 1, 1, tzinfo=UTC)

    # Load all manuscripts assigned to any candidate editor for workload & profile text.
    handled_ms = list(
        db.scalars(
            select(Manuscript).where(Manuscript.assigned_editor_id.in_(candidate_ids))
        ).all()
    )
    active_loads: dict[int, int] = defaultdict(int)
    annual_loads: dict[int, int] = defaultdict(int)
    handled_by_editor: dict[int, list[Manuscript]] = defaultdict(list)

    for ms in handled_ms:
        if ms.assigned_editor_id is None:
            continue
        eid = ms.assigned_editor_id
        if ms.status not in _INACTIVE_EDIT_STATUSES:
            active_loads[eid] += 1
        ms_ts = ms.submitted_at or ms.created_at
        if ms.status != ManuscriptStatus.DRAFT.value and ms_ts is not None:
            if _ensure_utc(ms_ts) >= year_start:
                annual_loads[eid] += 1
        if ms.id != manuscript.id:
            handled_by_editor[eid].append(ms)

    authored_by_user = _load_authored_manuscripts_by_user(
        db,
        user_ids=candidate_ids,
        user_emails_to_id=email_to_id,
        exclude_manuscript_id=manuscript.id,
    )

    profile_texts: dict[int, str] = {}
    for cand in candidates:
        expertise_str = " ".join(cand.expertise_keywords or [])
        parts = [expertise_str, expertise_str]
        seen_ms_ids: set[int] = set()
        for ms in handled_by_editor.get(cand.id, []) + authored_by_user.get(cand.id, []):
            if ms.id in seen_ms_ids:
                continue
            seen_ms_ids.add(ms.id)
            parts.append(_build_manuscript_text(ms))
        profile_texts[cand.id] = " ".join(p for p in parts if p)

    coi_map = evaluate_coi_for_candidates(db, manuscript=manuscript, candidates=candidates)
    reliability_map = _compute_reliability_metrics(db, user_ids=candidate_ids)

    return _rank_candidates(
        manuscript=manuscript,
        candidates=candidates,
        candidate_profile_texts=profile_texts,
        active_loads=active_loads,
        max_active_loads={c.id: c.max_active_edits for c in candidates},
        annual_loads=annual_loads,
        annual_quotas={c.id: c.annual_edit_quota for c in candidates},
        capacity_reason_key="active_edit_capacity_reached",
        annual_reason_key="annual_edit_quota_reached",
        coi_map=coi_map,
        reliability_map=reliability_map,
        include_conflicted=include_conflicted,
    )


def recommend_editors_for_manuscript(
    db: Session,
    *,
    manuscript_id: int,
    current_user: User,
    include_conflicted: bool = False,
) -> list[CandidateRecommendationItem]:
    """Rank active journal handling_editor candidates for a manuscript (Chief Editor or Admin)."""
    manuscript = manuscript_service.get_manuscript_or_404(db, manuscript_id)
    if not manuscript_service.has_chief_editorial_access(
        db,
        manuscript=manuscript,
        user=current_user,
    ):
        raise ForbiddenError(
            "Only a non-conflicted Chief Editor of this journal or a System Admin can request editor recommendations.",
            code="chief_editor_required",
            details={"journal_id": manuscript.journal_id, "manuscript_id": manuscript.id},
        )
    return rank_editor_candidates(
        db,
        manuscript=manuscript,
        include_conflicted=include_conflicted,
    )


def rank_reviewer_candidates(
    db: Session,
    *,
    manuscript: Manuscript,
    include_conflicted: bool = False,
) -> list[CandidateRecommendationItem]:
    """Rank active journal reviewer candidates for a manuscript without HTTP RBAC checks."""
    candidates = list(
        db.scalars(
            select(User)
            .join(JournalMembership, JournalMembership.user_id == User.id)
            .where(
                JournalMembership.journal_id == manuscript.journal_id,
                JournalMembership.role == JournalRole.REVIEWER.value,
                User.is_active.is_(True),
            )
            .order_by(User.id.asc())
        ).all()
    )
    if not candidates:
        return []

    candidate_ids = [c.id for c in candidates]
    email_to_id = {c.email.strip().lower(): c.id for c in candidates}
    year_start = datetime(datetime.now(UTC).year, 1, 1, tzinfo=UTC)

    invitations = list(
        db.scalars(
            select(ReviewInvitation)
            .options(selectinload(ReviewInvitation.manuscript))
            .where(ReviewInvitation.reviewer_id.in_(candidate_ids))
        ).all()
    )
    active_loads: dict[int, int] = defaultdict(int)
    annual_loads: dict[int, int] = defaultdict(int)
    reviewed_by_user: dict[int, list[Manuscript]] = defaultdict(list)

    for inv in invitations:
        if inv.status in {
            ReviewInvitationStatus.PENDING.value,
            ReviewInvitationStatus.ACCEPTED.value,
        }:
            active_loads[inv.reviewer_id] += 1
        if inv.status in {
            ReviewInvitationStatus.PENDING.value,
            ReviewInvitationStatus.ACCEPTED.value,
            ReviewInvitationStatus.COMPLETED.value,
        } and inv.created_at is not None and _ensure_utc(inv.created_at) >= year_start:
            annual_loads[inv.reviewer_id] += 1
        if (
            inv.status == ReviewInvitationStatus.COMPLETED.value
            and inv.manuscript is not None
            and inv.manuscript.id != manuscript.id
        ):
            reviewed_by_user[inv.reviewer_id].append(inv.manuscript)

    # Also include manuscripts from Review rows directly if any exist.
    reviews = list(
        db.scalars(
            select(Review)
            .options(selectinload(Review.manuscript))
            .where(
                Review.reviewer_id.in_(candidate_ids),
                Review.manuscript_id != manuscript.id,
            )
        ).all()
    )
    for rev in reviews:
        if rev.manuscript is not None:
            reviewed_by_user[rev.reviewer_id].append(rev.manuscript)

    authored_by_user = _load_authored_manuscripts_by_user(
        db,
        user_ids=candidate_ids,
        user_emails_to_id=email_to_id,
        exclude_manuscript_id=manuscript.id,
    )

    profile_texts: dict[int, str] = {}
    for cand in candidates:
        expertise_str = " ".join(cand.expertise_keywords or [])
        parts = [expertise_str, expertise_str]
        seen_ms_ids: set[int] = set()
        for ms in reviewed_by_user.get(cand.id, []) + authored_by_user.get(cand.id, []):
            if ms.id in seen_ms_ids:
                continue
            seen_ms_ids.add(ms.id)
            parts.append(_build_manuscript_text(ms))
        profile_texts[cand.id] = " ".join(p for p in parts if p)

    coi_map = evaluate_coi_for_candidates(db, manuscript=manuscript, candidates=candidates)
    reliability_map = _compute_reliability_metrics(db, user_ids=candidate_ids)

    return _rank_candidates(
        manuscript=manuscript,
        candidates=candidates,
        candidate_profile_texts=profile_texts,
        active_loads=active_loads,
        max_active_loads={c.id: c.max_active_reviews for c in candidates},
        annual_loads=annual_loads,
        annual_quotas={c.id: c.annual_review_quota for c in candidates},
        capacity_reason_key="active_review_capacity_reached",
        annual_reason_key="annual_review_quota_reached",
        coi_map=coi_map,
        reliability_map=reliability_map,
        include_conflicted=include_conflicted,
    )


def recommend_reviewers_for_manuscript(
    db: Session,
    *,
    manuscript_id: int,
    current_user: User,
    include_conflicted: bool = False,
) -> list[CandidateRecommendationItem]:
    """Rank active journal reviewer candidates for a manuscript (Handling Editor, Chief Editor, or Admin)."""
    manuscript = manuscript_service.get_manuscript_or_404(db, manuscript_id)
    if not manuscript_service.has_editorial_access(
        db,
        manuscript=manuscript,
        user=current_user,
    ):
        raise ForbiddenError(
            "Only the assigned Handling Editor, non-conflicted Chief Editor, or System Admin can request reviewer recommendations.",
            code="editorial_permission_required",
            details={"journal_id": manuscript.journal_id, "manuscript_id": manuscript.id},
        )
    return rank_reviewer_candidates(
        db,
        manuscript=manuscript,
        include_conflicted=include_conflicted,
    )
