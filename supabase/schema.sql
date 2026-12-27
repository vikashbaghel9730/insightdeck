-- Run once in Supabase: SQL Editor > New query > paste > Run. Running it again is safe.

create table if not exists public.subscriptions (
    user_id      uuid primary key references auth.users (id) on delete cascade,
    plan         text not null default 'free' check (plan in ('free', 'pro', 'team')),
    expires_at   timestamptz not null default now() + interval '7 days',  -- the free trial
    uploads_used integer not null default 0,
    cancelled    boolean not null default false
);

create table if not exists public.payments (
    order_id   text primary key,
    user_id    uuid not null references auth.users (id) on delete cascade,
    plan       text not null check (plan in ('pro', 'team')),
    amount     integer not null,  -- in paise
    payment_id text,
    created_at timestamptz not null default now(),
    paid_at    timestamptz
);

create table if not exists public.team_members (
    owner_id uuid not null references auth.users (id) on delete cascade,
    email    text not null check (email = lower(email)),
    primary key (owner_id, email)
);
create index if not exists team_members_email on public.team_members (email);

-- Users may read their own subscription and change nothing. Only the backend (service role) writes.
alter table public.subscriptions enable row level security;
alter table public.payments enable row level security;
alter table public.team_members enable row level security;

drop policy if exists "read own subscription" on public.subscriptions;
create policy "read own subscription" on public.subscriptions
    for select to authenticated using ((select auth.uid()) = user_id);

revoke all on public.subscriptions, public.payments, public.team_members from anon, authenticated;
grant select on public.subscriptions to authenticated;
grant select, insert, update, delete on public.subscriptions, public.payments, public.team_members to service_role;

-- Every new user starts the free trial.
create or replace function public.start_trial() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
    insert into public.subscriptions (user_id) values (new.id) on conflict do nothing;
    return new;
end $$;

drop trigger if exists start_trial on auth.users;
create trigger start_trial after insert on auth.users
    for each row execute function public.start_trial();

insert into public.subscriptions (user_id) select id from auth.users on conflict do nothing;

-- Count one upload, unless the limit is reached. Returns whether it was allowed.
create or replace function public.use_upload(p_user uuid, p_limit integer) returns boolean
language plpgsql set search_path = '' as $$
begin
    update public.subscriptions set uploads_used = uploads_used + 1
    where user_id = p_user and uploads_used < p_limit and expires_at > now();
    return found;
end $$;

-- Mark an order as paid and add one month. A second call for the same order changes nothing.
create or replace function public.activate_order(p_order text, p_payment text) returns boolean
language plpgsql set search_path = '' as $$
declare
    paid public.payments;
begin
    update public.payments set paid_at = now(), payment_id = p_payment
    where order_id = p_order and paid_at is null
    returning * into paid;
    if not found then
        return false;
    end if;
    insert into public.subscriptions as s (user_id, plan, expires_at)
    values (paid.user_id, paid.plan, now() + interval '1 month')
    on conflict (user_id) do update set
        -- Renewing early adds to the time left. A different plan starts today.
        expires_at = case when s.plan = excluded.plan and s.expires_at > now()
                          then s.expires_at + interval '1 month' else excluded.expires_at end,
        plan = excluded.plan,
        cancelled = false;
    return true;
end $$;

-- By default anyone could call these through the API, so take that away.
revoke execute on function public.start_trial(), public.use_upload(uuid, integer),
    public.activate_order(text, text) from public, anon, authenticated;
grant execute on function public.use_upload(uuid, integer), public.activate_order(text, text) to service_role;
