-- Belote Coinchée : comptes (username unique) + historique des parties,
-- pour les joueurs connectés ET les invités anonymes.
--
-- Aligne la base sur ce que fait auth.js. Idempotent : peut être rejoué.
--
-- Modèle :
--   * players       : 1 ligne par compte (username unique, email, auth_user_id),
--                     créée automatiquement par un trigger à l'inscription.
--   * game_history  : 1 ligne par partie terminée ET par joueur humain qui
--                     l'enregistre. user_id = compte connecté, ou null pour un
--                     invité (player_id = "anon_<uuid>" généré par le navigateur).
--
-- Fonctions exposées au navigateur (clé anon) :
--   * username_available(username)      -> bool  (inscription)
--   * email_for_username(username)      -> text  (connexion par username)
--   * claim_anonymous_games(anon_id)    -> int   (rattache les parties jouées
--                                                  en invité au compte connecté)

-- ------------------------------------------------------------------
-- players
-- ------------------------------------------------------------------
create table if not exists public.players (
  id uuid primary key default gen_random_uuid(),
  username text unique not null,
  email text unique,
  auth_user_id uuid references auth.users on delete cascade,
  created_at timestamptz not null default now()
);
alter table public.players add column if not exists email text;
alter table public.players alter column email drop not null;

alter table public.players drop constraint if exists players_auth_user_id_fkey;
alter table public.players
  add constraint players_auth_user_id_fkey
  foreign key (auth_user_id) references auth.users (id) on delete cascade;

create unique index if not exists players_auth_user_uidx
  on public.players (auth_user_id);
create unique index if not exists players_username_lower_uidx
  on public.players (lower(username));

alter table public.players enable row level security;

drop policy if exists "players_select_own" on public.players;
create policy "players_select_own" on public.players
  for select to authenticated using ((select auth.uid()) = auth_user_id);

-- Plus d'insertion directe depuis le navigateur : le trigger s'en charge
-- (fonctionne aussi quand la confirmation email est activée, sans session).
drop policy if exists "players_insert_own" on public.players;

revoke all on table public.players from anon, authenticated;
grant select on table public.players to authenticated;

create or replace function public.handle_new_user()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  wanted text := nullif(btrim(new.raw_user_meta_data ->> 'username'), '');
begin
  if wanted is not null then
    insert into public.players (username, email, auth_user_id)
    values (wanted, new.email, new.id);
  end if;
  return new;
end;
$$;

drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created
  after insert on auth.users
  for each row execute function public.handle_new_user();

-- Garde l'email de players synchronisé si l'utilisateur le change.
create or replace function public.handle_user_email_change()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  update public.players set email = new.email where auth_user_id = new.id;
  return new;
end;
$$;

drop trigger if exists on_auth_user_email_changed on auth.users;
create trigger on_auth_user_email_changed
  after update of email on auth.users
  for each row when (old.email is distinct from new.email)
  execute function public.handle_user_email_change();

create or replace function public.username_available(p_username text)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select not exists (
    select 1 from public.players where lower(username) = lower(btrim(p_username))
  );
$$;

create or replace function public.email_for_username(p_username text)
returns text
language sql
stable
security definer
set search_path = ''
as $$
  select email from public.players
  where lower(username) = lower(btrim(p_username))
  limit 1;
$$;

revoke all on function public.handle_new_user() from public, anon, authenticated;
revoke all on function public.handle_user_email_change() from public, anon, authenticated;
revoke all on function public.username_available(text) from public;
revoke all on function public.email_for_username(text) from public;
grant execute on function public.username_available(text) to anon, authenticated;
grant execute on function public.email_for_username(text) to anon, authenticated;

-- ------------------------------------------------------------------
-- game_history
-- ------------------------------------------------------------------
create table if not exists public.game_history (
  id uuid primary key default gen_random_uuid(),
  user_id uuid references auth.users on delete cascade,
  player_id text not null,
  room_code text,
  host_player_id text,
  seat1 text,
  seat2 text,
  seat3 text,
  seat4 text,
  score_a integer not null default 0,
  score_b integer not null default 0,
  winner_team smallint,
  played_at timestamptz not null default now(),
  game_data jsonb
);

alter table public.game_history alter column room_code drop not null;
alter table public.game_history add column if not exists game_id text;
alter table public.game_history add column if not exists target_score integer not null default 0;
alter table public.game_history add column if not exists donne_count integer not null default 0;
alter table public.game_history add column if not exists my_seat smallint;
alter table public.game_history add column if not exists my_team smallint;

-- La table est vide à la création de cette migration ; sécurité si elle ne
-- l'est plus : on remplit game_id avant de le rendre obligatoire.
update public.game_history set game_id = id::text where game_id is null;
alter table public.game_history alter column game_id set not null;

alter table public.game_history drop constraint if exists game_history_user_id_fkey;
alter table public.game_history
  add constraint game_history_user_id_fkey
  foreign key (user_id) references auth.users (id) on delete cascade;

alter table public.game_history drop constraint if exists game_history_player_game_key;
alter table public.game_history
  add constraint game_history_player_game_key unique (player_id, game_id);

alter table public.game_history drop constraint if exists game_history_winner_team_check;
alter table public.game_history
  add constraint game_history_winner_team_check check (winner_team in (0, 1));
alter table public.game_history drop constraint if exists game_history_my_team_check;
alter table public.game_history
  add constraint game_history_my_team_check check (my_team is null or my_team in (0, 1));
alter table public.game_history drop constraint if exists game_history_my_seat_check;
alter table public.game_history
  add constraint game_history_my_seat_check check (my_seat is null or my_seat between 0 and 3);

create index if not exists game_history_user_played_idx
  on public.game_history (user_id, played_at desc);
create index if not exists game_history_player_played_idx
  on public.game_history (player_id, played_at desc);

alter table public.game_history enable row level security;

drop policy if exists "game_history_select_own" on public.game_history;
create policy "game_history_select_own" on public.game_history
  for select to authenticated using ((select auth.uid()) = user_id);

drop policy if exists "game_history_insert_own" on public.game_history;
create policy "game_history_insert_own" on public.game_history
  for insert to authenticated
  with check ((select auth.uid()) = user_id);

-- Invité : insertion seule, jamais de lecture. Il ne peut pas usurper un
-- compte (user_id doit être null) et son player_id est un id anonyme.
drop policy if exists "game_history_insert_anon" on public.game_history;
create policy "game_history_insert_anon" on public.game_history
  for insert to anon
  with check (user_id is null and player_id like 'anon\_%');

revoke all on table public.game_history from anon, authenticated;
grant select, insert on table public.game_history to authenticated;
grant insert on table public.game_history to anon;

-- Rattache au compte connecté les parties jouées en invité sur cet appareil.
-- L'id anonyme est un UUID aléatoire connu du seul navigateur qui l'a créé.
create or replace function public.claim_anonymous_games(p_anon_id text)
returns integer
language plpgsql
security definer
set search_path = ''
as $$
declare
  uid uuid := auth.uid();
  claimed integer;
begin
  if uid is null or p_anon_id is null or p_anon_id not like 'anon\_%' then
    return 0;
  end if;
  update public.game_history g
     set user_id = uid
   where g.player_id = p_anon_id
     and g.user_id is null;
  get diagnostics claimed = row_count;
  return claimed;
end;
$$;

revoke all on function public.claim_anonymous_games(text) from public, anon;
grant execute on function public.claim_anonymous_games(text) to authenticated;
