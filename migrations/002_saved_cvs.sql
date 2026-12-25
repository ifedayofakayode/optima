-- Optima: saved CVs and jobs
-- Run all of this once in Supabase > SQL Editor. It is safe to run again.
-- Everything happens together: if any line fails, nothing is changed.

begin;

-- 1. One saved CV per person, reused for every job
create table if not exists public.cvs (
    user_id uuid primary key default auth.uid() references auth.users(id) on delete cascade,
    file_name text not null default '',
    raw_text text not null,
    parsed jsonb,
    updated_at timestamptz not null default now()
);

-- 2. One row per job: the advert, the answers, the finished CV and the cover letter
create table if not exists public.applications (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
    status text not null default 'questions' check (status in ('questions', 'writing', 'ready')),
    job_text text not null,
    job_title text not null default '',
    company text not null default '',
    job_check jsonb not null default '{}'::jsonb,
    answers jsonb not null default '[]'::jsonb,
    resume jsonb,
    changes jsonb not null default '[]'::jsonb,
    letter jsonb,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);
create index if not exists applications_by_person on public.applications (user_id, created_at desc);
create index if not exists usage_by_person on public.usage (user_id, kind, created_at);

-- 3. People can only ever reach their own rows
alter table public.cvs enable row level security;
alter table public.applications enable row level security;
drop policy if exists "Own CV only" on public.cvs;
create policy "Own CV only" on public.cvs for all to authenticated
    using (auth.uid() = user_id) with check (auth.uid() = user_id);
drop policy if exists "Own jobs only" on public.applications;
create policy "Own jobs only" on public.applications for all to authenticated
    using (auth.uid() = user_id) with check (auth.uid() = user_id);
revoke all on public.cvs, public.applications from anon, authenticated;
grant select, insert, update, delete on public.cvs, public.applications to authenticated;
grant all on public.cvs, public.applications to service_role;

-- 4. Nobody can erase or edit their usage to get more free jobs
alter table public.usage enable row level security;
revoke update, delete, truncate on public.usage from anon, authenticated;

-- 5. When someone deletes their account, everything they own goes with it
do $$
declare link record;
begin
    for link in
        select c.conname, c.conrelid::regclass as owner, a.attname
        from pg_constraint c
        join pg_attribute a on a.attrelid = c.conrelid and a.attnum = c.conkey[1]
        where c.contype = 'f' and c.confrelid = 'auth.users'::regclass and c.confdeltype <> 'c'
          and array_length(c.conkey, 1) = 1
          and c.conrelid in (select oid from pg_class where relnamespace = 'public'::regnamespace
                             and relname in ('profiles', 'payments', 'usage', 'analyses'))
    loop
        execute format('alter table %s drop constraint %I', link.owner, link.conname);
        execute format('alter table %s add constraint %I foreign key (%I) references auth.users(id) on delete cascade',
                       link.owner, link.conname, link.attname);
    end loop;
end $$;

commit;

notify pgrst, 'reload schema';

-- 6. Check. You should see four rows, all saying OK.
select 'CVs: private to their owner' as check_name,
       case when (select relrowsecurity from pg_class where oid = 'public.cvs'::regclass)
             and not has_table_privilege('anon', 'public.cvs', 'select') then 'OK' else 'PROBLEM' end as result
union all
select 'jobs: private to their owner',
       case when (select relrowsecurity from pg_class where oid = 'public.applications'::regclass)
             and not has_table_privilege('anon', 'public.applications', 'select') then 'OK' else 'PROBLEM' end
union all
select 'usage: customers can''t change it',
       case when not has_table_privilege('authenticated', 'public.usage', 'delete')
             and not has_table_privilege('authenticated', 'public.usage', 'update') then 'OK' else 'PROBLEM' end
union all
select 'deleting an account: nothing is left behind',
       case when not exists (select 1 from pg_constraint where contype = 'f' and confrelid = 'auth.users'::regclass
                             and connamespace = 'public'::regnamespace and confdeltype not in ('c', 'n'))
            then 'OK' else 'PROBLEM' end;
