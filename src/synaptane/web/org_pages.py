"""An organization's pages: settings, members, AI, embeddings, webhooks."""

import base64
from typing import Annotated
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Form
from fastapi.responses import HTMLResponse, Response

from synaptane.ai import agents_client, cli_agents, pricing
from synaptane.ai.base import DEFAULT_MODELS, EFFORTS
from synaptane.ai.embeddings import DEFAULT_EMBEDDING_MODELS, EMBEDDING_PROVIDERS
from synaptane.core.access import Action, OrgRole, can
from synaptane.core.errors import Label, SynaptaneError, invalid, not_found
from synaptane.services import (
    Actor,
    accounts,
    ai_settings,
    budget,
    embedding_budget,
    forges,
    git_sync,
    groups,
    invitations,
    jobs,
    mail,
    organizations,
    semantic,
    spaces,
    vocation,
    webhooks,
)
from synaptane.storage.models import Organization, Space
from synaptane.web.i18n import format_day
from synaptane.web.pages import (
    Csrf,
    Page,
    WebPage,
    _confirmed,
    failure,
    org_url,
    redirect,
    space_settings_url,
)

router = APIRouter()


def _org_page(
    page: Page,
    actor: Actor,
    org: Organization,
    section: str,
    template: str,
    status_code: int = 200,
    **extra: object,
) -> HTMLResponse:
    manage = can(actor.access, Action.MANAGE_ORG, org_id=org.id)
    if section != "spaces" and not manage:
        raise not_found("Page not found.")
    return page.render(
        template,
        status_code=status_code,
        org=org,
        section=section,
        manage=manage,
        **extra,
    )


@router.get("/o/{org_slug}", response_class=HTMLResponse)
def organization_page(page: WebPage, org_slug: str) -> Response:
    actor = page.user_actor()
    org = organizations.get_organization(page.db, actor, org_slug)
    return _org_page(
        page,
        actor,
        org,
        "spaces",
        "org-spaces.html",
        org_spaces=spaces.list_spaces(page.db, actor, org),
    )


@router.get("/o/{org_slug}/-/new-space", response_class=HTMLResponse)
def organization_new_space(page: WebPage, org_slug: str) -> Response:
    actor = page.user_actor()
    org = organizations.get_organization(page.db, actor, org_slug)
    return _org_page(
        page,
        actor,
        org,
        "spaces",
        "org-new-space.html",
        templates=list(vocation.TEMPLATES.values()),
    )


@router.get("/o/{org_slug}/-/members", response_class=HTMLResponse)
def organization_members_page(page: WebPage, org_slug: str) -> Response:
    actor = page.user_actor()
    org = organizations.get_organization(page.db, actor, org_slug)
    manage = can(actor.access, Action.MANAGE_ORG, org_id=org.id)
    members = organizations.list_members(page.db, actor, org) if manage else []
    joined = groups.memberships(page.db, actor, org) if manage else {}
    pending = invitations.pending(page.db, actor, org) if manage else []
    notes: dict[str, Label] = {}
    removal: dict[str, Label] = {}
    for user, _ in members:
        names = ", ".join(joined.get(user.id, []))
        if len(joined.get(user.id, [])) == 1:
            notes[user.username] = Label("Group: {names}", names=names)
            removal[user.username] = Label("They also leave the group {names}.", names=names)
        elif names:
            notes[user.username] = Label("Groups: {names}", names=names)
            removal[user.username] = Label("They also leave the groups {names}.", names=names)
    return _org_page(
        page,
        actor,
        org,
        "members",
        "org-members.html",
        members=members,
        member_notes=notes,
        remove_notes=removal,
        people=accounts.directory(page.db, actor) if manage else [],
        invitations=pending,
        invitation_groups=invitations.invited_groups(page.db, (i.id for i in pending)),
        org_groups=groups.details(page.db, actor, org) if manage else [],
        org_spaces=spaces.list_spaces(page.db, actor, org),
        mail_ready=mail.configured(page.db),
    )


@router.get("/o/{org_slug}/-/ai", response_class=HTMLResponse)
def organization_ai_page(page: WebPage, org_slug: str) -> Response:
    actor = page.user_actor()
    org = organizations.get_organization(page.db, actor, org_slug)
    manage = can(actor.access, Action.MANAGE_ORG, org_id=org.id)
    view = ai_settings.view(page.db, actor, page.box, org) if manage else None
    state = agents_client.read_state(page.settings.data_dir)
    container = state is not None and state.container
    return _org_page(
        page,
        actor,
        org,
        "ai",
        "org-ai.html",
        ai=view,
        efforts=EFFORTS,
        spending=budget.spending(page.db, org.id) if view else None,
        suggested_budget=budget.SUGGESTED_BUDGET,
        public_price=(
            pricing.tariff(view.provider, view.model)
            if view
            else pricing.tariff("anthropic", DEFAULT_MODELS["anthropic"])
        ),
        docker=cli_agents.in_docker(),
        # Where the CLIs run: the agents container, or the worker (as the worker last said).
        agents_container=container,
        cli_login={p: cli_agents.login_command(p, container=container) for p in cli_agents.LOGIN},
        # Old sign-in in the data volume (before the worker's volume): only the folders'
        # existence is tested, Synaptane reads nothing there and does not move them.
        legacy_logins=[str(p) for p in cli_agents.legacy_logins(page.settings.data_dir)],
        legacy_cleanup=cli_agents.legacy_cleanup(page.settings.data_dir),
    )


def _embeddings_page(
    page: Page, actor: Actor, org: Organization, status_code: int = 200, **extra: object
) -> HTMLResponse:
    manage = can(actor.access, Action.MANAGE_ORG, org_id=org.id)
    view = semantic.view(page.db, actor, page.box, org) if manage else None
    return _org_page(
        page,
        actor,
        org,
        "semantic",
        "org-embeddings.html",
        status_code,
        embeddings=view,
        price_for=semantic.billed_model(view.provider, view.model, view.base_url) if view else "",
        embedding_providers=EMBEDDING_PROVIDERS,
        space_costs=embedding_budget.by_space(page.db, org.id) if manage else [],
        embedding_costs=embedding_budget.totals(page.db, org.id) if manage else {},
        default_models=DEFAULT_EMBEDDING_MODELS,
        **extra,
    )


@router.get("/o/{org_slug}/-/embeddings", response_class=HTMLResponse)
def organization_embeddings_page(page: WebPage, org_slug: str) -> Response:
    actor = page.user_actor()
    org = organizations.get_organization(page.db, actor, org_slug)
    return _embeddings_page(page, actor, org)


def _pending_key(page: Page, context: str, sealed: str) -> str:
    """Key typed in a form that was shown again: it travels encrypted, never in clear."""
    try:
        return page.box.decrypt(base64.urlsafe_b64decode(sealed), context)
    except Exception:  # noqa: BLE001 — none, damaged, or typed for another destination
        return ""


@router.post("/o/{org_slug}/-/embeddings", response_class=HTMLResponse)
def organization_embeddings_save(
    page: WebPage,
    org_slug: str,
    csrf: Csrf,
    provider: Annotated[str, Form()],
    model: Annotated[str, Form()] = "",
    base_url: Annotated[str, Form()] = "",
    api_key: Annotated[str, Form()] = "",
    pending_key: Annotated[str, Form()] = "",
    clear_key: Annotated[bool, Form()] = False,
    meaning_min_similarity: Annotated[str, Form()] = "",
    monthly_budget: Annotated[str, Form()] = "",
    price_per_million: Annotated[str, Form()] = "",
    price_shown: Annotated[str, Form()] = "",
    price_for: Annotated[str, Form()] = "",
) -> Response:
    """`price_shown` and `price_for`: the price the form displayed and the model it belongs to.
    Left as displayed, it is not applied to another model: the form comes back without it, and
    whatever is entered then is taken, the same price included."""
    actor = page.check_csrf(csrf)
    org = organizations.get_organization(page.db, actor, org_slug)
    saved = semantic.view(page.db, actor, page.box, org)  # access check
    # Like a saved key, a key typed for one destination is never sent to another.
    context = f"embeddings-form:{org.id}:{actor.user.id}:{provider}:{base_url.strip()}"
    key = "" if clear_key else (api_key or _pending_key(page, context, pending_key))
    chosen = semantic.billed_model(provider, model, base_url)

    def again(price: str, **extra: object) -> Response:
        """Nothing is saved: the form as typed."""
        page.db.rollback()
        sealed = page.box.encrypt(key, context) if key else b""
        typed = {
            "provider": provider,
            "model": model,
            "base_url": base_url,
            "pending_key": base64.urlsafe_b64encode(sealed).decode(),
            "clear_key": clear_key,
            "meaning_min_similarity": meaning_min_similarity,
            "monthly_budget": monthly_budget,
            "price": price,
            "price_for": chosen,
        }
        return _embeddings_page(page, actor, org, 400, typed=typed, **extra)

    try:
        price = ai_settings.amount(price_per_million, "Input price")
        if price_for:
            untouched = price_per_million == price_shown
        else:  # sent without the form: compared with what is saved
            untouched = saved is not None and price == saved.price_per_million
            if saved:
                price_for = semantic.billed_model(saved.provider, saved.model, saved.base_url)
        if price is not None and untouched and price_for != chosen:
            return again(
                "",
                refused_price=price,
                refused_from=price_for,
                public_price=embedding_budget.rate_of(
                    provider, semantic.model_of(provider, model), None
                ),
            )
        semantic.configure(
            page.db,
            actor,
            page.box,
            org,
            provider=provider,
            model=model,
            base_url=base_url,
            api_key="" if clear_key else (key or None),
            meaning_min_similarity=semantic.parse_floor(meaning_min_similarity),
            monthly_budget=ai_settings.amount(monthly_budget, "Monthly budget"),
            price_per_million=price,
        )
    except SynaptaneError as error:
        return again(price_per_million, error=error)
    return redirect(f"{org_url(org)}/-/embeddings", page, "Embedding provider saved.")


@router.get("/o/{org_slug}/-/webhooks", response_class=HTMLResponse)
def organization_webhooks_page(page: WebPage, org_slug: str) -> Response:
    actor = page.user_actor()
    org = organizations.get_organization(page.db, actor, org_slug)
    manage = can(actor.access, Action.MANAGE_ORG, org_id=org.id)
    return _org_page(
        page,
        actor,
        org,
        "webhooks",
        "org-webhooks.html",
        webhooks=webhooks.list_webhooks(page.db, actor, org) if manage else [],
        webhook_events=webhooks.EVENTS,
    )


@router.get("/o/{org_slug}/-/settings", response_class=HTMLResponse)
def organization_settings_page(page: WebPage, org_slug: str) -> Response:
    actor = page.user_actor()
    org = organizations.get_organization(page.db, actor, org_slug)
    return _org_page(
        page,
        actor,
        org,
        "settings",
        "org-settings.html",
        org_spaces=spaces.list_spaces(page.db, actor, org),
    )


@router.post("/o/{org_slug}/-/update")
def organization_update(
    page: WebPage,
    org_slug: str,
    csrf: Csrf,
    name: Annotated[str, Form()],
    description: Annotated[str, Form()] = "",
) -> Response:
    actor = page.check_csrf(csrf)
    org = organizations.get_organization(page.db, actor, org_slug)
    try:
        organizations.update_organization(page.db, actor, org, name=name, description=description)
    except SynaptaneError as error:
        return failure(f"{org_url(org)}/-/settings", page, error)
    return redirect(f"{org_url(org)}/-/settings", page, "Organization updated.")


@router.post("/o/{org_slug}/-/default-role")
def organization_default_role(
    page: WebPage,
    org_slug: str,
    csrf: Csrf,
    default_space_role: Annotated[str, Form()],
) -> Response:
    actor = page.check_csrf(csrf)
    org = organizations.get_organization(page.db, actor, org_slug)
    try:
        organizations.update_organization(
            page.db, actor, org, default_space_role=default_space_role
        )
    except SynaptaneError as error:
        return failure(f"{org_url(org)}/-/settings", page, error)
    return redirect(f"{org_url(org)}/-/settings", page, "Default role saved.")


@router.post("/o/{org_slug}/-/delete")
def organization_delete(
    page: WebPage, org_slug: str, csrf: Csrf, confirm: Annotated[str, Form()] = ""
) -> Response:
    actor = page.check_csrf(csrf)
    org = organizations.get_organization(page.db, actor, org_slug)
    try:
        _confirmed(confirm, org.slug)
        organizations.delete_organization(page.db, actor, org)
    except SynaptaneError as error:
        return failure(f"{org_url(org)}/-/settings", page, error)
    return redirect("/admin", page, "Organization deleted.")


@router.post("/o/{org_slug}/-/spaces")
def space_create(
    page: WebPage,
    org_slug: str,
    csrf: Csrf,
    slug: Annotated[str, Form()],
    name: Annotated[str, Form()],
    description: Annotated[str, Form()] = "",
    repo_url: Annotated[str, Form()] = "",
    branch: Annotated[str, Form()] = "main",
    vocation_template: Annotated[str, Form()] = "",
    restricted: Annotated[bool, Form()] = False,
    repo_mode: Annotated[str, Form()] = "existing",
    provider: Annotated[str, Form()] = "github",
    gitlab_url: Annotated[str, Form()] = "",
    repo_owner: Annotated[str, Form()] = "",
    repo_name: Annotated[str, Form()] = "",
    repo_token: Annotated[str, Form()] = "",
) -> Response:
    """`repo_mode`: "existing" (address entered) or "create" (repository created by Synaptane
    on GitHub or GitLab with `repo_token`, which is never saved)."""
    actor = page.check_csrf(csrf)
    org = organizations.get_organization(page.db, actor, org_slug)
    created = None
    started: list[UUID] = []  # spaces whose purpose waits on disk for the first sync
    try:
        chosen = vocation.template(vocation_template) if vocation_template else None

        def start_with(space: Space) -> None:
            if chosen is not None:
                started.append(space.id)  # before: a failure may come after the writing
                vocation.start_with(page.db, actor, page.workspace, space, chosen)

        if repo_mode == "create":
            space, created = forges.create_space_with_repository(
                page.db,
                actor,
                page.box,
                org,
                forges.NewRepository(provider, repo_token, repo_owner, repo_name, gitlab_url),
                slug=slug,
                name=name,
                description=description,
                branch=branch,
                restricted=restricted,
                allow_private=page.settings.allow_private_webhooks,
                public_host=urlsplit(page.settings.public_url).netloc,
                then=start_with,
            )
        else:
            # Required in the form too; checked here for a browser without JavaScript.
            if not repo_url.strip():
                raise invalid(
                    "Enter the address of the Git repository, or choose to have it created."
                )
            space = spaces.create_space(
                page.db,
                actor,
                org,
                slug=slug,
                name=name,
                description=description,
                repo_url=repo_url,
                branch=branch,
                restricted=restricted,
            )
            start_with(space)
    except SynaptaneError as error:
        # The space was not created after all: its pending purpose goes too.
        for space_id in started:
            vocation.pending_file(page.workspace.clone_path(space_id)).unlink(missing_ok=True)
        return failure(f"{org_url(org)}/-/new-space", page, error)
    if space.repo_url:
        jobs.enqueue(page.db, git_sync.SYNC, space.id)
    if created is None:
        return redirect(
            space_settings_url(space, "git"),
            page,
            "Space created. Next step: give Synaptane access to the Git repository.",
        )
    if created.access_error is not None:
        return redirect(
            space_settings_url(space, "git"),
            page,
            "Space created, and its repository {address} created on {provider}, but Synaptane "
            "could not set up its access: {reason} The repository was not deleted: enter its "
            "credentials below.",
            kind="warning",
            address=created.web_url,
            provider=created.provider_name,
            reason=Label(created.access_error.template, **created.access_error.params),
        )
    if created.token_expires is not None:
        return redirect(
            space_settings_url(space, "git"),
            page,
            "Space created, and its private repository {address} created on {provider}: Synaptane "
            "is preparing it. Its access token expires on {date}: renew it before then.",
            address=created.web_url,
            provider=created.provider_name,
            date=format_day(created.token_expires, page.locale),
        )
    return redirect(
        space_settings_url(space, "git"),
        page,
        "Space created, and its private repository {address} created on {provider}: Synaptane is "
        "preparing it.",
        address=created.web_url,
        provider=created.provider_name,
    )


@router.post("/o/{org_slug}/-/members")
def organization_member_set(
    page: WebPage,
    org_slug: str,
    csrf: Csrf,
    username: Annotated[str, Form()],
    role: Annotated[OrgRole, Form()],
) -> Response:
    actor = page.check_csrf(csrf)
    org = organizations.get_organization(page.db, actor, org_slug)
    try:
        user = accounts.get_user(page.db, username)
        organizations.set_member(page.db, actor, org, user, role)
    except SynaptaneError as error:
        return failure(f"{org_url(org)}/-/members", page, error)
    return redirect(f"{org_url(org)}/-/members", page, "Member saved.")


@router.post("/o/{org_slug}/-/members/{username}/remove")
def organization_member_remove(page: WebPage, org_slug: str, username: str, csrf: Csrf) -> Response:
    actor = page.check_csrf(csrf)
    org = organizations.get_organization(page.db, actor, org_slug)
    try:
        organizations.remove_member(page.db, actor, org, accounts.get_user(page.db, username))
    except SynaptaneError as error:
        return failure(f"{org_url(org)}/-/members", page, error)
    return redirect(f"{org_url(org)}/-/members", page, "Member removed.")
