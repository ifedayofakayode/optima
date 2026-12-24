-- Optima: secure payments
-- Run all of this once in Supabase > SQL Editor. It is safe to run again.
-- Everything happens together: if any line fails, nothing is changed.

begin;

-- 1. Columns and tables the app needs
alter table public.profiles
    add column if not exists plan text not null default 'free',
    add column if not exists plan_expires_at timestamptz;

create table if not exists public.payments (
    id uuid default gen_random_uuid() primary key,
    user_id uuid references auth.users(id) on delete cascade,
    reference text unique not null,
    plan_code text not null,
    amount_kobo integer not null,   -- smallest unit: kobo for NGN, cents for USD
    status text not null default 'pending',
    created_at timestamptz default now()
);
alter table public.payments
    add column if not exists currency text not null default 'NGN',
    add column if not exists paid_at timestamptz;
update public.payments set currency = 'USD' where reference like 'polar-%' and currency <> 'USD';

-- One payment reference can only ever exist once
create unique index if not exists payments_reference_once on public.payments (reference);

-- 2. Customers may look at their own payments, and nothing else
alter table public.payments enable row level security;
do $$
declare rule record;
begin
    for rule in select policyname from pg_policies where schemaname = 'public' and tablename = 'payments' loop
        execute format('drop policy %I on public.payments', rule.policyname);
    end loop;
end $$;
create policy "Users can view their own payments"
    on public.payments for select to authenticated
    using (auth.uid() = user_id);
revoke all on public.payments from anon, authenticated;
grant select on public.payments to authenticated;
grant all on public.payments to service_role;

-- 3. Customers can't give themselves a paid plan
create or replace function public.protect_plan_fields()
returns trigger language plpgsql set search_path = '' as $$
begin
    if current_user in ('anon', 'authenticated') then
        if tg_op = 'INSERT' then
            new.plan := 'free';
            new.plan_expires_at := null;
        elsif new.plan is distinct from old.plan
           or new.plan_expires_at is distinct from old.plan_expires_at then
            raise exception 'Plan details can only be changed by a payment' using errcode = '42501';
        end if;
    end if;
    return new;
end $$;
drop trigger if exists protect_plan_fields on public.profiles;
create trigger protect_plan_fields
    before insert or update on public.profiles
    for each row execute function public.protect_plan_fields();

-- 4. Use a payment once: mark it paid and extend the plan in a single step
create or replace function public.activate_payment(p_reference text, p_days integer)
returns table (outcome text, new_expiry timestamptz)
language plpgsql set search_path = '' as $$
declare
    pay public.payments%rowtype;
    key_column text;
begin
    if p_days is null or p_days < 1 or p_days > 366 then
        raise exception 'Invalid plan length';
    end if;

    -- profiles may be keyed by "user_id" or "id"
    select column_name into key_column from information_schema.columns
    where table_schema = 'public' and table_name = 'profiles' and column_name in ('user_id', 'id')
    order by column_name desc limit 1;

    -- "for update" makes a second request for the same payment wait its turn
    select * into pay from public.payments where reference = p_reference for update;
    if not found then
        return query select 'not_found'::text, null::timestamptz;
        return;
    end if;

    if pay.status = 'success' then
        outcome := 'already_active';
        execute format('select plan_expires_at from public.profiles where %I = $1', key_column)
            into new_expiry using pay.user_id;
        return next;
        return;
    end if;

    execute format(
        'update public.profiles set plan = ''pro'',
            plan_expires_at = greatest(coalesce(plan_expires_at, now()), now()) + make_interval(days => $2)
         where %I = $1 returning plan_expires_at', key_column)
        into new_expiry using pay.user_id, p_days;
    if new_expiry is null then
        raise exception 'No profile found for this payment';  -- nothing is saved, so it can be retried
    end if;

    update public.payments set status = 'success', paid_at = now() where id = pay.id;
    outcome := 'activated';
    return next;
end $$;
revoke all on function public.activate_payment(text, integer) from public, anon, authenticated;
grant execute on function public.activate_payment(text, integer) to service_role;

commit;

-- Tell Supabase's API about the new function straight away
notify pgrst, 'reload schema';

-- 5. Check. You should see four rows, all saying OK.
select 'payments: customers can only read' as check_name,
       case when not has_table_privilege('authenticated', 'public.payments', 'insert')
             and not has_table_privilege('authenticated', 'public.payments', 'update')
             and not has_table_privilege('authenticated', 'public.payments', 'delete')
             and not has_table_privilege('anon', 'public.payments', 'select')
            then 'OK' else 'PROBLEM' end as result
union all
select 'payments: row security is on',
       case when relrowsecurity then 'OK' else 'PROBLEM' end from pg_class where oid = 'public.payments'::regclass
union all
select 'profiles: plan is protected',
       case when exists (select 1 from pg_trigger where tgname = 'protect_plan_fields'
                         and tgrelid = 'public.profiles'::regclass and tgenabled = 'O')
            then 'OK' else 'PROBLEM' end
union all
select 'activation: only your server can run it',
       case when not has_function_privilege('authenticated', 'public.activate_payment(text, integer)', 'execute')
             and not has_function_privilege('anon', 'public.activate_payment(text, integer)', 'execute')
             and has_function_privilege('service_role', 'public.activate_payment(text, integer)', 'execute')
            then 'OK' else 'PROBLEM' end;
