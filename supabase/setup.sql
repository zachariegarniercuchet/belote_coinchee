-- Belote Coinchée : comptes (username unique) + historique des parties,
-- pour les joueurs connectés ET les invités anonymes.
--
-- Aligne la base sur ce que fait auth.js. Idempotent : peut être rejoué.
--
-- Modèle :
--   * players       : 1 ligne par compte (username unique, auth_user_id),
--                     créée automatiquement par un trigger à l'inscription.
--   * game_history  : 1 ligne par partie terminée ET par joueur humain qui
--                     l'enregistre. user_id = compte connecté, ou null pour un
--                     invité (player_id = "anon_<uuid>" généré par le navigateur).
--
-- Fonctions exposées au navigateur (clé anon) :
--   * username_available(username)      -> bool  (inscription)
--   * claim_anonymous_games(anon_id)    -> int   (rattache les parties jouées
--                                                  en invité au compte connecté)

-- ------------------------------------------------------------------
-- players
-- ------------------------------------------------------------------
create table if not exists public.players (
  id uuid primary key default gen_random_uuid(),
  username text unique not null,
  auth_user_id uuid references auth.users on delete cascade,
  created_at timestamptz not null default now()
);
drop trigger if exists on_auth_user_email_changed on auth.users;
drop function if exists public.handle_user_email_change();
drop function if exists public.email_for_username(text);
alter table public.players drop column if exists email;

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
  base_name text := left(btrim(coalesce(
    nullif(new.raw_user_meta_data ->> 'username', ''),
    nullif(new.raw_user_meta_data ->> 'display_name', ''),
    nullif(new.raw_user_meta_data ->> 'full_name', ''),
    nullif(new.raw_user_meta_data ->> 'name', ''),
    nullif(split_part(coalesce(new.email, ''), '@', 1), ''),
    'Joueur'
  )), 20);
  candidate text;
  existing_username text;
  suffix integer := 0;
begin
  if base_name = '' then
    base_name := 'Joueur';
  end if;
  candidate := base_name;
  loop
    insert into public.players (username, auth_user_id)
    values (candidate, new.id)
    on conflict do nothing;
    if found then
      exit;
    end if;
    select username into existing_username
      from public.players
     where auth_user_id = new.id;
    if found then
      exit;
    end if;
    suffix := suffix + 1;
    if suffix > 999999 then
      raise exception 'impossible de créer un pseudo unique';
    end if;
    candidate := left(base_name, 20 - length(suffix::text)) || suffix::text;
  end loop;
  return new;
end;
$$;

drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created
  after insert on auth.users
  for each row execute function public.handle_new_user();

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


revoke all on function public.handle_new_user() from public, anon, authenticated;
revoke all on function public.username_available(text) from public;
grant execute on function public.username_available(text) to anon, authenticated;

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

-- ------------------------------------------------------------------
-- BeloElo : classement des bots et des comptes humains
-- ------------------------------------------------------------------
create table if not exists public.beloelo_players (
  player_key text primary key,
  kind text not null check (kind in ('bot', 'human')),
  bot_id text,
  user_id uuid references auth.users (id) on delete cascade,
  rating double precision not null default 1500,
  games integer not null default 0 check (games >= 0),
  updated_at timestamptz not null default now(),
  constraint beloelo_players_identity_check check (
    (kind = 'bot' and bot_id is not null and user_id is null) or
    (kind = 'human' and user_id is not null and bot_id is null)
  )
);

create unique index if not exists beloelo_players_bot_id_uidx
  on public.beloelo_players (bot_id) where bot_id is not null;
create unique index if not exists beloelo_players_user_id_uidx
  on public.beloelo_players (user_id) where user_id is not null;

create table if not exists public.beloelo_pairs (
  player_a text not null references public.beloelo_players (player_key) on delete cascade,
  player_b text not null references public.beloelo_players (player_key) on delete cascade,
  bonus double precision not null default 0,
  games integer not null default 0 check (games >= 0),
  primary key (player_a, player_b),
  constraint beloelo_pairs_order_check check (player_a <= player_b)
);

create table if not exists public.beloelo_games (
  game_id text primary key,
  applied_at timestamptz not null default now()
);

insert into public.beloelo_players (player_key, kind, bot_id, rating, games)
values
  ('bot:spark', 'bot', 'spark', 968.14, 20105),
  ('bot:spark_v1', 'bot', 'spark_v1', 1066.51, 20001),
  ('bot:spark_v2', 'bot', 'spark_v2', 1128.93, 20084),
  ('bot:spark_v3', 'bot', 'spark_v3', 1173.91, 20005),
  ('bot:brooklyn_v1', 'bot', 'brooklyn_v1', 1121.97, 20117),
  ('bot:brooklyn_v2', 'bot', 'brooklyn_v2', 1053.91, 20081),
  ('bot:brooklyn_v3', 'bot', 'brooklyn_v3', 1269.53, 20094),
  ('bot:brooklyn_v4', 'bot', 'brooklyn_v4', 1164.53, 20029),
  ('bot:brooklyn_v5', 'bot', 'brooklyn_v5', 1142.53, 20010),
  ('bot:neuro_v1', 'bot', 'neuro_v1', 1392.54, 20088),
  ('bot:neuro_v2', 'bot', 'neuro_v2', 1475.45, 20058),
  ('bot:neuro_v3', 'bot', 'neuro_v3', 2120.20, 20126),
  ('bot:heuristic', 'bot', 'heuristic', 941.57, 20133),
  ('bot:random', 'bot', 'random', -575.05, 20004)
on conflict (player_key) do nothing;

alter table public.beloelo_players enable row level security;
alter table public.beloelo_pairs enable row level security;
alter table public.beloelo_games enable row level security;

drop policy if exists "beloelo_players_select_bots" on public.beloelo_players;
create policy "beloelo_players_select_bots" on public.beloelo_players
  for select to anon, authenticated using (kind = 'bot');

drop policy if exists "beloelo_players_select_own" on public.beloelo_players;
create policy "beloelo_players_select_own" on public.beloelo_players
  for select to authenticated
  using (kind = 'human' and user_id = (select auth.uid()));

revoke all on table public.beloelo_players from anon, authenticated;
grant select on table public.beloelo_players to anon, authenticated;

revoke all on table public.beloelo_pairs from anon, authenticated;
revoke all on table public.beloelo_games from anon, authenticated;

create or replace function public.beloelo_apply_game(
  p_game_id text,
  p_participants jsonb,
  p_score_a numeric,
  p_score_b numeric
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_game_id text := btrim(coalesce(p_game_id, ''));
  v_score_a double precision;
  v_score_b double precision;
  v_uid uuid := auth.uid();
  v_kinds text[] := array[]::text[];
  v_keys text[] := array[]::text[];
  v_persistent boolean[] := array[]::boolean[];
  v_ratings double precision[] := array[]::double precision[];
  v_games integer[] := array[]::integer[];
  v_persistent_keys text[] := array[]::text[];
  v_rating_map jsonb := '{}'::jsonb;
  v_games_map jsonb := '{}'::jsonb;
  v_change_map jsonb := '{}'::jsonb;
  v_seat_changes double precision[] := array[0.0, 0.0, 0.0, 0.0];
  v_team_rating double precision[] := array[]::double precision[];
  v_team_pair_ok boolean[] := array[]::boolean[];
  v_team_pa text[] := array[]::text[];
  v_team_pb text[] := array[]::text[];
  v_pa text[] := array[]::text[];
  v_pb text[] := array[]::text[];
  v_pgain double precision[] := array[]::double precision[];
  v_pair_count integer := 0;
  v_human_ids uuid[] := array[]::uuid[];
  v_elem jsonb;
  v_kind text;
  v_bot_id text;
  v_user_text text;
  v_user_id uuid;
  v_key text;
  v_pa_key text;
  v_pb_key text;
  v_inserted text;
  v_i integer;
  v_j integer;
  v_scan integer;
  v_team integer;
  v_idx integer;
  v_r double precision;
  v_g integer;
  v_a double precision;
  v_b double precision;
  v_bonus double precision;
  v_e double precision;
  v_w double precision;
  v_m double precision;
  v_delta double precision;
  v_k double precision;
  v_seat_delta double precision;
begin
  if v_game_id = '' or length(v_game_id) > 128 then
    raise exception 'identifiant de partie invalide' using errcode = '22023';
  end if;
  if p_participants is null or jsonb_typeof(p_participants) <> 'array'
     or jsonb_array_length(p_participants) <> 4 then
    raise exception 'la partie doit avoir exactement 4 participants' using errcode = '22023';
  end if;
  if p_score_a is null or p_score_b is null or p_score_a < 0 or p_score_b < 0 then
    raise exception 'scores de partie invalides' using errcode = '22023';
  end if;
  v_score_a := p_score_a::double precision;
  v_score_b := p_score_b::double precision;

  for v_i in 0..3 loop
    v_elem := p_participants -> v_i;
    if v_elem is null or jsonb_typeof(v_elem) <> 'object' then
      raise exception 'participant invalide au siège %', v_i using errcode = '22023';
    end if;
    v_kind := lower(btrim(coalesce(v_elem ->> 'kind', '')));
    if v_kind = 'bot' then
      v_bot_id := btrim(coalesce(v_elem ->> 'bot_id', ''));
      if v_bot_id = '' or length(v_bot_id) > 100 then
        raise exception 'identifiant de bot invalide au siège %', v_i using errcode = '22023';
      end if;
      v_kinds := array_append(v_kinds, 'bot');
      v_keys := array_append(v_keys, 'bot:' || v_bot_id);
      v_persistent := array_append(v_persistent, true);
    elsif v_kind = 'human' then
      v_user_text := btrim(coalesce(v_elem ->> 'user_id', ''));
      if v_user_text !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' then
        raise exception 'identifiant de compte invalide au siège %', v_i using errcode = '22023';
      end if;
      v_user_id := v_user_text::uuid;
      v_human_ids := array_append(v_human_ids, v_user_id);
      v_kinds := array_append(v_kinds, 'human');
      v_keys := array_append(v_keys, 'user:' || v_user_id::text);
      v_persistent := array_append(v_persistent, true);
    elsif v_kind = 'guest' then
      v_kinds := array_append(v_kinds, 'guest');
      v_keys := array_append(v_keys, 'guest:' || v_i::text);
      v_persistent := array_append(v_persistent, false);
    else
      raise exception 'type de participant invalide au siège %', v_i using errcode = '22023';
    end if;
  end loop;

  if cardinality(v_human_ids) > 0 then
    if v_uid is null or not (v_uid = any(v_human_ids)) then
      raise exception 'appelant non autorisé pour cette partie' using errcode = '42501';
    end if;
  end if;

  insert into public.beloelo_games (game_id)
  values (v_game_id)
  on conflict (game_id) do nothing
  returning game_id into v_inserted;
  if v_inserted is null then
    return jsonb_build_object(
      'applied', false,
      'ratings', '{}'::jsonb,
      'changes', '{}'::jsonb,
      'games', '{}'::jsonb
    );
  end if;

  for v_i in 1..4 loop
    if v_persistent[v_i] then
      v_key := v_keys[v_i];
      if not (v_key = any(v_persistent_keys)) then
        v_persistent_keys := array_append(v_persistent_keys, v_key);
        select rating, games into v_r, v_g
          from public.beloelo_players
         where player_key = v_key;
        if not found then
          if v_kinds[v_i] = 'bot' then
            insert into public.beloelo_players (player_key, kind, bot_id, rating, games)
            values (v_key, 'bot', substring(v_key from 5), 1500, 0)
            on conflict (player_key) do nothing;
          else
            insert into public.beloelo_players (player_key, kind, user_id, rating, games)
            values (v_key, 'human', substring(v_key from 6)::uuid, 1500, 0)
            on conflict (player_key) do nothing;
          end if;
          select rating, games into v_r, v_g
            from public.beloelo_players
           where player_key = v_key;
        end if;
        v_rating_map := jsonb_set(v_rating_map, array[v_key], to_jsonb(v_r), true);
        v_games_map := jsonb_set(v_games_map, array[v_key], to_jsonb(v_g), true);
        v_change_map := jsonb_set(v_change_map, array[v_key],
                                  to_jsonb(0.0::double precision), true);
      end if;
      v_ratings := array_append(v_ratings, (v_rating_map ->> v_key)::double precision);
      v_games := array_append(v_games, (v_games_map ->> v_key)::integer);
    else
      v_ratings := array_append(v_ratings, 1500.0);
      v_games := array_append(v_games, 0);
    end if;
  end loop;

  for v_team in 1..2 loop
    if v_team = 1 then
      v_i := 1; v_j := 3;
    else
      v_i := 2; v_j := 4;
    end if;
    v_a := 0.5 * (v_ratings[v_i] + v_ratings[v_j]);
    if v_persistent[v_i] and v_persistent[v_j] then
      if v_keys[v_i] <= v_keys[v_j] then
        v_pa_key := v_keys[v_i]; v_pb_key := v_keys[v_j];
      else
        v_pa_key := v_keys[v_j]; v_pb_key := v_keys[v_i];
      end if;
      select bonus into v_bonus
        from public.beloelo_pairs
       where player_a = v_pa_key and player_b = v_pb_key;
      if not found then
        v_bonus := 0.0;
      end if;
      v_a := v_a + greatest(0.0, v_bonus);
      v_team_pair_ok := array_append(v_team_pair_ok, true);
    else
      v_pa_key := v_keys[v_i];
      v_pb_key := v_keys[v_j];
      v_team_pair_ok := array_append(v_team_pair_ok, false);
    end if;
    v_team_pa := array_append(v_team_pa, v_pa_key);
    v_team_pb := array_append(v_team_pb, v_pb_key);
    v_team_rating := array_append(v_team_rating, v_a);
  end loop;

  v_e := 1.0 / (1.0 + power(10.0::double precision,
                            -(v_team_rating[1] - v_team_rating[2]) / 400.0));
  if v_score_a > v_score_b then
    v_w := 1.0;
  elsif v_score_a < v_score_b then
    v_w := 0.0;
  else
    v_w := 0.5;
  end if;
  if v_score_a + v_score_b <= 0 then
    v_m := 0.0;
  else
    v_m := abs(v_score_a - v_score_b) / (v_score_a + v_score_b);
  end if;
  v_delta := v_m * (v_w - v_e);

  v_seat_changes := array[0.0, 0.0, 0.0, 0.0];
  for v_i in 1..4 loop
    if v_persistent[v_i] then
      v_g := v_games[v_i];
      if v_g < 30 then
        v_k := 200.0;
      elsif v_g < 100 then
        v_k := 100.0;
      else
        v_k := 50.0;
      end if;
      if v_i = 1 or v_i = 3 then
        v_seat_delta := v_k * v_delta;
      else
        v_seat_delta := -v_k * v_delta;
      end if;
      v_seat_changes[v_i] := v_seat_delta;
      v_key := v_keys[v_i];
      v_a := coalesce((v_change_map ->> v_key)::double precision, 0.0) + v_seat_delta;
      v_change_map := jsonb_set(v_change_map, array[v_key], to_jsonb(v_a), true);
    else
      v_seat_changes[v_i] := 0.0;
    end if;
  end loop;

  for v_team in 1..2 loop
    if v_team_pair_ok[v_team] then
      if v_team = 1 then
        v_i := 1; v_j := 3;
      else
        v_i := 2; v_j := 4;
      end if;
      v_a := 0.5 * (v_seat_changes[v_i] + v_seat_changes[v_j]);
      v_idx := null;
      if v_pair_count > 0 then
        for v_scan in 1..v_pair_count loop
          if v_pa[v_scan] = v_team_pa[v_team] and v_pb[v_scan] = v_team_pb[v_team] then
            v_idx := v_scan;
            exit;
          end if;
        end loop;
      end if;
      if v_idx is null then
        v_pair_count := v_pair_count + 1;
        v_pa := array_append(v_pa, v_team_pa[v_team]);
        v_pb := array_append(v_pb, v_team_pb[v_team]);
        v_pgain := array_append(v_pgain, v_a);
      else
        v_pgain[v_idx] := v_pgain[v_idx] + v_a;
      end if;
    end if;
  end loop;

  if v_pair_count > 0 then
    for v_idx in 1..v_pair_count loop
      insert into public.beloelo_pairs (player_a, player_b, bonus, games)
      values (v_pa[v_idx], v_pb[v_idx], v_pgain[v_idx], 1)
      on conflict (player_a, player_b) do update
        set bonus = public.beloelo_pairs.bonus + excluded.bonus,
            games = public.beloelo_pairs.games + 1;
    end loop;
  end if;

  if cardinality(v_persistent_keys) > 0 then
    for v_idx in 1..cardinality(v_persistent_keys) loop
      v_key := v_persistent_keys[v_idx];
      v_a := (v_change_map ->> v_key)::double precision;
      v_r := (v_rating_map ->> v_key)::double precision + v_a;
      update public.beloelo_players
         set rating = v_r,
             games = games + 1,
             updated_at = now()
       where player_key = v_key
       returning rating, games into v_r, v_g;
      v_rating_map := jsonb_set(v_rating_map, array[v_key], to_jsonb(v_r), true);
      v_games_map := jsonb_set(v_games_map, array[v_key], to_jsonb(v_g), true);
    end loop;
  end if;

  return jsonb_build_object(
    'applied', true,
    'ratings', v_rating_map,
    'changes', v_change_map,
    'games', v_games_map
  );
end;
$$;

revoke all on function public.beloelo_apply_game(text, jsonb, numeric, numeric) from public;
grant execute on function public.beloelo_apply_game(text, jsonb, numeric, numeric)
  to anon, authenticated;

-- Amis : demandes, liste et statistiques agrégées d'un ami.
--
-- Modèle :
--   * friendships : une ligne par paire de comptes, statut 'pending' puis
--     'accepted'. Aucun accès direct en écriture : tout passe par les RPC
--     ci-dessous, qui vérifient auth.uid().
--   * Recherche par nom d'utilisateur exact uniquement (pas d'annuaire) :
--     on ne peut découvrir un compte qu'en connaissant déjà son pseudo.
--   * Un ami ne voit que des statistiques agrégées calculées côté serveur,
--     jamais ses parties, ses mains ni les autres joueurs.

create table if not exists public.friendships (
  id uuid primary key default gen_random_uuid(),
  requester_id uuid not null references auth.users (id) on delete cascade,
  addressee_id uuid not null references auth.users (id) on delete cascade,
  status text not null default 'pending' check (status in ('pending', 'accepted')),
  created_at timestamptz not null default now(),
  responded_at timestamptz,
  constraint friendships_no_self check (requester_id <> addressee_id)
);

-- Une seule relation par paire, dans un sens ou dans l'autre.
create unique index if not exists friendships_pair_uidx
  on public.friendships (
    least(requester_id, addressee_id),
    greatest(requester_id, addressee_id)
  );

create index if not exists friendships_requester_idx
  on public.friendships (requester_id);
create index if not exists friendships_addressee_idx
  on public.friendships (addressee_id);

alter table public.friendships enable row level security;

drop policy if exists "friendships_select_involved" on public.friendships;
create policy "friendships_select_involved" on public.friendships
  for select to authenticated
  using ((select auth.uid()) in (requester_id, addressee_id));

revoke all on table public.friendships from anon, authenticated;
grant select on table public.friendships to authenticated;

-- ------------------------------------------------------------------
-- Recherche d'un compte par nom d'utilisateur exact.
-- Retourne found=false si aucun compte ne porte ce pseudo, sinon found, self,
-- user_id, username, status
-- ('none' | 'pending_out' | 'pending_in' | 'friends') et friendship_id.
-- ------------------------------------------------------------------
create or replace function public.friends_search(p_username text)
returns jsonb
language plpgsql
stable
security definer
set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_target public.players%rowtype;
  v_row public.friendships%rowtype;
  v_status text := 'none';
begin
  if v_uid is null then
    raise exception 'authentification requise' using errcode = '42501';
  end if;
  select * into v_target
    from public.players
   where lower(username) = lower(btrim(coalesce(p_username, '')))
   limit 1;
  if not found or v_target.auth_user_id is null then
    return jsonb_build_object('found', false);
  end if;
  if v_target.auth_user_id = v_uid then
    return jsonb_build_object('found', true, 'self', true, 'username', v_target.username);
  end if;
  select * into v_row
    from public.friendships
   where (requester_id = v_uid and addressee_id = v_target.auth_user_id)
      or (requester_id = v_target.auth_user_id and addressee_id = v_uid)
   limit 1;
  if found then
    if v_row.status = 'accepted' then
      v_status := 'friends';
    elsif v_row.requester_id = v_uid then
      v_status := 'pending_out';
    else
      v_status := 'pending_in';
    end if;
  end if;
  return jsonb_build_object(
    'found', true,
    'self', false,
    'user_id', v_target.auth_user_id,
    'username', v_target.username,
    'status', v_status,
    'friendship_id', v_row.id
  );
end;
$$;

-- ------------------------------------------------------------------
-- Liste des demandes (reçues/envoyées) et amis du compte connecté.
-- ------------------------------------------------------------------
drop function if exists public.friends_list();
create function public.friends_list()
returns table (
  friendship_id uuid,
  user_id uuid,
  username text,
  status text,
  direction text,
  created_at timestamptz,
  pair_bonus double precision,
  pair_games integer,
  games_together bigint,
  wins_together bigint
)
language sql
stable
security definer
set search_path = ''
as $$
  with relations as (
    select f.id, f.status, f.created_at,
           case when f.requester_id = (select auth.uid())
                then f.addressee_id else f.requester_id end as other_id,
           case when f.requester_id = (select auth.uid())
                then 'out' else 'in' end as direction,
           p.username
      from public.friendships f
      join public.players p
        on p.auth_user_id = case when f.requester_id = (select auth.uid())
                                 then f.addressee_id else f.requester_id end
     where (select auth.uid()) in (f.requester_id, f.addressee_id)
  )
  select r.id,
         r.other_id,
         r.username,
         r.status,
         r.direction,
         r.created_at,
         case when r.status = 'accepted' then bp.bonus else null end,
         case when r.status = 'accepted' then coalesce(bp.games, 0) else 0 end,
         case when r.status = 'accepted' then coalesce(duo.games_together, 0) else 0 end,
         case when r.status = 'accepted' then coalesce(duo.wins_together, 0) else 0 end
    from relations r
    left join public.beloelo_pairs bp
      on r.status = 'accepted'
     and bp.player_a = least('user:' || (select auth.uid())::text, 'user:' || r.other_id::text)
     and bp.player_b = greatest('user:' || (select auth.uid())::text, 'user:' || r.other_id::text)
    left join lateral (
      select count(distinct a.game_id) as games_together,
             count(distinct a.game_id) filter (where a.winner_team = a.my_team) as wins_together
        from public.game_history a
        join public.game_history b on b.game_id = a.game_id
       where r.status = 'accepted'
         and a.user_id = r.other_id
         and b.user_id = (select auth.uid())
         and a.my_team = b.my_team
         and a.my_team is not null
    ) duo on true
   order by r.status desc, lower(r.username);
$$;

-- ------------------------------------------------------------------
-- Envoyer une demande d'ami (ou accepter automatiquement une demande
-- réciproque déjà reçue de ce joueur).
-- Retourne status : 'pending_out' | 'friends' | 'self' | 'not_found'.
-- ------------------------------------------------------------------
create or replace function public.friends_request(p_username text)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_target public.players%rowtype;
  v_row public.friendships%rowtype;
begin
  if v_uid is null then
    raise exception 'authentification requise' using errcode = '42501';
  end if;
  select * into v_target
    from public.players
   where lower(username) = lower(btrim(coalesce(p_username, '')))
   limit 1;
  if not found or v_target.auth_user_id is null then
    return jsonb_build_object('status', 'not_found');
  end if;
  if v_target.auth_user_id = v_uid then
    return jsonb_build_object('status', 'self');
  end if;
  select * into v_row
    from public.friendships
   where (requester_id = v_uid and addressee_id = v_target.auth_user_id)
      or (requester_id = v_target.auth_user_id and addressee_id = v_uid)
   limit 1;
  if found then
    if v_row.status = 'accepted' then
      return jsonb_build_object('status', 'friends', 'friendship_id', v_row.id);
    elsif v_row.requester_id = v_uid then
      return jsonb_build_object('status', 'pending_out', 'friendship_id', v_row.id);
    else
      update public.friendships
         set status = 'accepted', responded_at = now()
       where id = v_row.id;
      return jsonb_build_object('status', 'friends', 'friendship_id', v_row.id);
    end if;
  end if;
  insert into public.friendships (requester_id, addressee_id)
  values (v_uid, v_target.auth_user_id)
  returning * into v_row;
  return jsonb_build_object('status', 'pending_out', 'friendship_id', v_row.id);
exception
  when unique_violation then
    -- Deux demandes simultanées : relire la relation gagnante.
    select * into v_row
      from public.friendships
     where (requester_id = v_uid and addressee_id = v_target.auth_user_id)
        or (requester_id = v_target.auth_user_id and addressee_id = v_uid)
     limit 1;
    if v_row.status = 'accepted' then
      return jsonb_build_object('status', 'friends', 'friendship_id', v_row.id);
    end if;
    return jsonb_build_object('status', 'pending_out', 'friendship_id', v_row.id);
end;
$$;

-- ------------------------------------------------------------------
-- Répondre à une demande reçue : accepter ou refuser (supprime la ligne).
-- Seul le destinataire d'une demande en attente peut répondre.
-- Retourne status : 'accepted' | 'declined' | 'not_found'.
-- ------------------------------------------------------------------
create or replace function public.friends_respond(p_friendship_id uuid, p_accept boolean)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_row public.friendships%rowtype;
begin
  if v_uid is null then
    raise exception 'authentification requise' using errcode = '42501';
  end if;
  select * into v_row
    from public.friendships
   where id = p_friendship_id
     and addressee_id = v_uid
     and status = 'pending';
  if not found then
    return jsonb_build_object('status', 'not_found');
  end if;
  if coalesce(p_accept, false) then
    update public.friendships
       set status = 'accepted', responded_at = now()
     where id = v_row.id;
    return jsonb_build_object('status', 'accepted', 'friendship_id', v_row.id);
  end if;
  delete from public.friendships where id = v_row.id;
  return jsonb_build_object('status', 'declined', 'friendship_id', v_row.id);
end;
$$;

-- ------------------------------------------------------------------
-- Retirer un ami ou annuler sa propre demande. Retourne true si supprimé.
-- ------------------------------------------------------------------
create or replace function public.friends_remove(p_friendship_id uuid)
returns boolean
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_deleted integer;
begin
  if v_uid is null then
    raise exception 'authentification requise' using errcode = '42501';
  end if;
  delete from public.friendships
   where id = p_friendship_id
     and v_uid in (requester_id, addressee_id);
  get diagnostics v_deleted = row_count;
  return v_deleted > 0;
end;
$$;

-- ------------------------------------------------------------------
-- Statistiques agrégées d'un ami (ou de soi-même). Même calcul que
-- computeStats d'auth.js à partir des résumés déjà enregistrés par le
-- serveur ; aucune main, aucune partie ni aucun autre joueur n'est exposé.
-- Retourne {"error":"forbidden"} sans amitié acceptée.
-- ------------------------------------------------------------------
create or replace function public.friends_stats(p_user_id uuid)
returns jsonb
language plpgsql
stable
security definer
set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_username text;
  v_allowed boolean := false;
  v_beloelo jsonb;
  v_games integer := 0;
  v_decided integer := 0;
  v_wins integer := 0;
  v_points_for bigint := 0;
  v_points_against bigint := 0;
  v_targets jsonb := '[]'::jsonb;
  v_analysed integer := 0;
  v_contract_deals integer := 0;
  v_contract_success integer := 0;
  v_declarer_deals integer := 0;
  v_declarer_success integer := 0;
  v_amounts jsonb := '{}'::jsonb;
  v_amount_array jsonb := '[]'::jsonb;
  v_coins_made integer := 0;
  v_coins_made_won integer := 0;
  v_coins_suffered integer := 0;
  v_coins_suffered_held integer := 0;
  v_row record;
  v_deal jsonb;
  v_declarer_team integer;
  v_declarer_seat integer;
  v_success boolean;
  v_amount integer;
  v_amount_label text;
  v_bucket jsonb;
begin
  if v_uid is null then
    raise exception 'authentification requise' using errcode = '42501';
  end if;
  if p_user_id is null then
    return jsonb_build_object('error', 'invalid');
  end if;

  select coalesce((select p.username from public.players p
                    where p.auth_user_id = p_user_id limit 1), 'Joueur')
    into v_username;

  if p_user_id = v_uid then
    v_allowed := true;
  else
    select exists (
      select 1 from public.friendships f
       where f.status = 'accepted'
         and ((f.requester_id = v_uid and f.addressee_id = p_user_id)
           or (f.requester_id = p_user_id and f.addressee_id = v_uid))
    ) into v_allowed;
  end if;
  if not v_allowed then
    return jsonb_build_object('error', 'forbidden');
  end if;

  select count(*),
         count(*) filter (where my_team is not null),
         count(*) filter (where my_team is not null and winner_team = my_team),
         coalesce(sum(case when my_team = 0 then score_a
                           when my_team = 1 then score_b else 0 end), 0),
         coalesce(sum(case when my_team = 0 then score_b
                           when my_team = 1 then score_a else 0 end), 0)
    into v_games, v_decided, v_wins, v_points_for, v_points_against
    from public.game_history
   where user_id = p_user_id;

  select coalesce(jsonb_agg(jsonb_build_object(
           'target', t.target_score, 'games', t.games, 'wins', t.wins)
           order by t.target_score), '[]'::jsonb)
    into v_targets
    from (
      select target_score,
             count(*) as games,
             count(*) filter (where winner_team = my_team) as wins
        from public.game_history
       where user_id = p_user_id and my_team is not null
       group by target_score
    ) t;

  for v_row in
    select h.my_team, h.my_seat, h.game_data
      from public.game_history h
     where h.user_id = p_user_id
  loop
    if v_row.game_data is null
       or jsonb_typeof(v_row.game_data -> 'deal_summaries') <> 'array' then
      continue;
    end if;
    for v_deal in
      select value from jsonb_array_elements(v_row.game_data -> 'deal_summaries')
    loop
      if v_deal is null or jsonb_typeof(v_deal) <> 'object'
         or v_deal ->> 'declarer_team' is null then
        continue;
      end if;
      v_analysed := v_analysed + 1;
      v_declarer_team := (v_deal ->> 'declarer_team')::integer;
      v_success := coalesce((v_deal ->> 'success')::boolean, false);

      if v_row.my_team is not null and v_declarer_team = v_row.my_team then
        v_contract_deals := v_contract_deals + 1;
        if v_success then
          v_contract_success := v_contract_success + 1;
        end if;
        if coalesce((v_deal ->> 'capot')::boolean, false) then
          v_amount_label := 'Capot';
          v_amount := 10000;
        else
          v_amount := coalesce((v_deal ->> 'points')::integer, 0);
          v_amount_label := v_amount::text;
        end if;
        if not (v_amounts ? v_amount_label) then
          v_amounts := jsonb_set(v_amounts, array[v_amount_label],
            jsonb_build_object('label', v_amount_label, 'amount', v_amount,
                               'deals', 0, 'success', 0), true);
        end if;
        v_bucket := v_amounts -> v_amount_label;
        v_bucket := jsonb_set(v_bucket, array['deals'],
                              to_jsonb((v_bucket ->> 'deals')::integer + 1), true);
        if v_success then
          v_bucket := jsonb_set(v_bucket, array['success'],
                                to_jsonb((v_bucket ->> 'success')::integer + 1), true);
        end if;
        v_amounts := jsonb_set(v_amounts, array[v_amount_label], v_bucket, true);
      end if;

      if v_row.my_seat is not null and v_deal ->> 'declarer_seat' is not null then
        v_declarer_seat := (v_deal ->> 'declarer_seat')::integer;
        if v_declarer_seat = v_row.my_seat then
          v_declarer_deals := v_declarer_deals + 1;
          if v_success then
            v_declarer_success := v_declarer_success + 1;
          end if;
        end if;
      end if;

      if coalesce(v_deal ->> 'coinche', 'NONE') <> 'NONE'
         and v_row.my_team is not null
         and v_deal ->> 'coinche_by_team' is not null then
        if (v_deal ->> 'coinche_by_team')::integer = v_row.my_team then
          v_coins_made := v_coins_made + 1;
          if not v_success then
            v_coins_made_won := v_coins_made_won + 1;
          end if;
        else
          v_coins_suffered := v_coins_suffered + 1;
          if v_success then
            v_coins_suffered_held := v_coins_suffered_held + 1;
          end if;
        end if;
      end if;
    end loop;
  end loop;

  if v_amounts <> '{}'::jsonb then
    select coalesce(jsonb_agg(value order by (value ->> 'amount')::integer), '[]'::jsonb)
      into v_amount_array
      from jsonb_each(v_amounts);
  end if;

  v_beloelo := jsonb_build_object('rating', 1500, 'games', 0);
  select jsonb_build_object('rating', rating, 'games', games)
    into v_beloelo
    from public.beloelo_players
   where kind = 'human' and user_id = p_user_id;
  if v_beloelo is null then
    v_beloelo := jsonb_build_object('rating', 1500, 'games', 0);
  end if;

  return jsonb_build_object(
    'user_id', p_user_id,
    'username', v_username,
    'beloelo', v_beloelo,
    'games', v_games,
    'decided', v_decided,
    'wins', v_wins,
    'losses', v_decided - v_wins,
    'points_for', v_points_for,
    'points_against', v_points_against,
    'targets', v_targets,
    'analysed_deals', v_analysed,
    'contracts', jsonb_build_object(
      'deals', v_contract_deals,
      'success', v_contract_success,
      'as_declarer_deals', v_declarer_deals,
      'as_declarer_success', v_declarer_success,
      'by_amount', v_amount_array
    ),
    'coinches', jsonb_build_object(
      'made', v_coins_made,
      'made_won', v_coins_made_won,
      'suffered', v_coins_suffered,
      'suffered_held', v_coins_suffered_held
    )
  );
end;
$$;

revoke all on function public.friends_search(text) from public, anon;
revoke all on function public.friends_list() from public, anon;
revoke all on function public.friends_request(text) from public, anon;
revoke all on function public.friends_respond(uuid, boolean) from public, anon;
revoke all on function public.friends_remove(uuid) from public, anon;
revoke all on function public.friends_stats(uuid) from public, anon;
grant execute on function public.friends_search(text) to authenticated;
grant execute on function public.friends_list() to authenticated;
grant execute on function public.friends_request(text) to authenticated;
grant execute on function public.friends_respond(uuid, boolean) to authenticated;
grant execute on function public.friends_remove(uuid) to authenticated;
grant execute on function public.friends_stats(uuid) to authenticated;

-- ------------------------------------------------------------------
-- Historique BeloElo et statistiques communes filtrables
-- ------------------------------------------------------------------
create table if not exists public.beloelo_player_history (
  player_key text not null references public.beloelo_players (player_key) on delete cascade,
  game_count integer not null check (game_count >= 0),
  rating double precision not null,
  recorded_at timestamptz not null default now(),
  primary key (player_key, game_count)
);

create table if not exists public.beloelo_pair_history (
  player_a text not null references public.beloelo_players (player_key) on delete cascade,
  player_b text not null references public.beloelo_players (player_key) on delete cascade,
  game_count integer not null check (game_count >= 0),
  bonus double precision not null,
  recorded_at timestamptz not null default now(),
  primary key (player_a, player_b, game_count),
  constraint beloelo_pair_history_order_check check (player_a <= player_b)
);

alter table public.beloelo_player_history enable row level security;
alter table public.beloelo_pair_history enable row level security;
revoke all on table public.beloelo_player_history from anon, authenticated;
revoke all on table public.beloelo_pair_history from anon, authenticated;

insert into public.beloelo_player_history (player_key, game_count, rating, recorded_at)
select player_key, games, rating, updated_at
  from public.beloelo_players
on conflict (player_key, game_count) do nothing;

insert into public.beloelo_pair_history (player_a, player_b, game_count, bonus, recorded_at)
select player_a, player_b, games, bonus, now()
  from public.beloelo_pairs
on conflict (player_a, player_b, game_count) do nothing;

create or replace function public.record_beloelo_player_history()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if tg_op = 'UPDATE'
     and new.games = old.games
     and new.rating = old.rating then
    return new;
  end if;

  insert into public.beloelo_player_history (player_key, game_count, rating, recorded_at)
  values (new.player_key, new.games, new.rating, new.updated_at)
  on conflict (player_key, game_count) do update
    set rating = excluded.rating,
        recorded_at = excluded.recorded_at;
  return new;
end;
$$;

create or replace function public.record_beloelo_pair_history()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if tg_op = 'UPDATE'
     and new.games = old.games
     and new.bonus = old.bonus then
    return new;
  end if;

  insert into public.beloelo_pair_history
    (player_a, player_b, game_count, bonus, recorded_at)
  values (new.player_a, new.player_b, 0, 0, now())
  on conflict (player_a, player_b, game_count) do nothing;

  insert into public.beloelo_pair_history
    (player_a, player_b, game_count, bonus, recorded_at)
  values (new.player_a, new.player_b, new.games, new.bonus, now())
  on conflict (player_a, player_b, game_count) do update
    set bonus = excluded.bonus,
        recorded_at = excluded.recorded_at;
  return new;
end;
$$;

drop trigger if exists beloelo_player_history_after_change on public.beloelo_players;
create trigger beloelo_player_history_after_change
after insert or update on public.beloelo_players
for each row execute function public.record_beloelo_player_history();

drop trigger if exists beloelo_pair_history_after_change on public.beloelo_pairs;
create trigger beloelo_pair_history_after_change
after insert or update on public.beloelo_pairs
for each row execute function public.record_beloelo_pair_history();

revoke all on function public.record_beloelo_player_history() from public, anon, authenticated;
revoke all on function public.record_beloelo_pair_history() from public, anon, authenticated;

create or replace function public.beloelo_rating_history(p_user_id uuid)
returns table (game_count integer, rating double precision, recorded_at timestamptz)
language plpgsql
stable
security definer
set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
begin
  if v_uid is null or p_user_id is null then
    return;
  end if;

  if p_user_id <> v_uid and not exists (
    select 1
      from public.friendships f
     where f.status = 'accepted'
       and ((f.requester_id = v_uid and f.addressee_id = p_user_id)
         or (f.requester_id = p_user_id and f.addressee_id = v_uid))
  ) then
    return;
  end if;

  return query
  select h.game_count, h.rating, h.recorded_at
    from public.beloelo_player_history h
    join public.beloelo_players p on p.player_key = h.player_key
   where p.kind = 'human'
     and p.user_id = p_user_id
   order by h.game_count, h.recorded_at;
end;
$$;

create or replace function public.friends_pair_stats(
  p_friend_user_id uuid,
  p_last_n integer default 0
)
returns jsonb
language plpgsql
stable
security definer
set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_player_a text;
  v_player_b text;
  v_games bigint := 0;
  v_wins bigint := 0;
  v_pair_bonus double precision := 0;
  v_pair_games integer := 0;
  v_history jsonb := '[]'::jsonb;
begin
  if v_uid is null
     or p_friend_user_id is null
     or p_friend_user_id = v_uid
     or p_last_n is null
     or p_last_n not in (0, 10, 20, 50) then
    return jsonb_build_object('error', 'forbidden');
  end if;

  if not exists (
    select 1
      from public.friendships f
     where f.status = 'accepted'
       and ((f.requester_id = v_uid and f.addressee_id = p_friend_user_id)
         or (f.requester_id = p_friend_user_id and f.addressee_id = v_uid))
  ) then
    return jsonb_build_object('error', 'forbidden');
  end if;

  v_player_a := least('user:' || v_uid::text, 'user:' || p_friend_user_id::text);
  v_player_b := greatest('user:' || v_uid::text, 'user:' || p_friend_user_id::text);

  with pair_games as (
    select distinct a.game_id, a.winner_team, a.my_team,
           greatest(a.played_at, b.played_at) as played_at
      from public.game_history a
      join public.game_history b on b.game_id = a.game_id
     where a.user_id = v_uid
       and b.user_id = p_friend_user_id
       and a.my_team = b.my_team
       and a.my_team is not null
  ),
  selected_games as (
    select *
      from pair_games
     order by played_at desc, game_id desc
     limit nullif(p_last_n, 0)
  )
  select count(*),
         count(*) filter (where winner_team = my_team)
    into v_games, v_wins
    from selected_games;

  select coalesce(bp.bonus, 0), coalesce(bp.games, 0)
    into v_pair_bonus, v_pair_games
    from (select 1) seed
    left join public.beloelo_pairs bp
      on bp.player_a = v_player_a and bp.player_b = v_player_b;

  select coalesce(
    jsonb_agg(
      jsonb_build_object(
        'games', recent.game_count,
        'bonus', recent.bonus,
        'recorded_at', recent.recorded_at
      ) order by recent.game_count
    ),
    '[]'::jsonb
  )
    into v_history
    from (
      select h.game_count, h.bonus, h.recorded_at
        from public.beloelo_pair_history h
       where h.player_a = v_player_a and h.player_b = v_player_b
       order by h.game_count desc
       limit nullif(p_last_n, 0)
    ) recent;

  return jsonb_build_object(
    'games', v_games,
    'wins', v_wins,
    'pair_bonus', v_pair_bonus,
    'pair_games', v_pair_games,
    'history', v_history
  );
end;
$$;

revoke all on function public.beloelo_rating_history(uuid) from public, anon;
revoke all on function public.friends_pair_stats(uuid, integer) from public, anon;
grant execute on function public.beloelo_rating_history(uuid) to authenticated;
grant execute on function public.friends_pair_stats(uuid, integer) to authenticated;


-- Jeux de cartes personnalisés du mode entraînement.
--
-- Chaque compte connecté retrouve ses jeux sur tous ses appareils. Un invité
-- garde ses jeux dans le navigateur (localStorage) et ne peut pas écrire ici.
-- RLS : un compte ne lit, ne crée, ne modifie et ne supprime que ses lignes.
-- Un trigger valide le format (ids, noms, images) et plafonne à 20 jeux.

create table if not exists public.custom_decks (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users (id) on delete cascade,
  deck_key text not null,
  name text not null,
  cards jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint custom_decks_deck_key_check check (deck_key ~ '^[A-Za-z0-9_-]{1,48}$'),
  constraint custom_decks_name_check check (char_length(name) between 1 and 30),
  constraint custom_decks_cards_object_check check (jsonb_typeof(cards) = 'object'),
  constraint custom_decks_user_deck_key unique (user_id, deck_key)
);

create index if not exists custom_decks_user_created_idx
  on public.custom_decks (user_id, created_at);

create or replace function public.validate_custom_deck()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  allowed_cards constant text[] := array[
    'AS_PIQUE', 'AS_COEUR', 'AS_TREFLE', 'AS_CARREAU',
    'ROI_PIQUE', 'ROI_COEUR', 'ROI_TREFLE', 'ROI_CARREAU',
    'DAME_PIQUE', 'DAME_COEUR', 'DAME_TREFLE', 'DAME_CARREAU',
    'VALET_PIQUE', 'VALET_COEUR', 'VALET_TREFLE', 'VALET_CARREAU',
    'DIX_PIQUE', 'DIX_COEUR', 'DIX_TREFLE', 'DIX_CARREAU',
    'NEUF_PIQUE', 'NEUF_COEUR', 'NEUF_TREFLE', 'NEUF_CARREAU',
    'HUIT_PIQUE', 'HUIT_COEUR', 'HUIT_TREFLE', 'HUIT_CARREAU',
    'SEPT_PIQUE', 'SEPT_COEUR', 'SEPT_TREFLE', 'SEPT_CARREAU'
  ];
  v_key text;
  v_card jsonb;
  v_name_json jsonb;
  v_image_json jsonb;
  v_name text;
  v_image text;
  v_card_count integer;
  v_deck_count integer;
begin
  new.deck_key := btrim(coalesce(new.deck_key, ''));
  new.name := btrim(coalesce(new.name, ''));
  if new.deck_key !~ '^[A-Za-z0-9_-]{1,48}$' then
    raise exception 'identifiant de jeu invalide' using errcode = '22023';
  end if;
  if char_length(new.name) < 1 or char_length(new.name) > 30 then
    raise exception 'nom de jeu invalide' using errcode = '22023';
  end if;
  if new.cards is null or jsonb_typeof(new.cards) <> 'object' then
    raise exception 'cartes invalides' using errcode = '22023';
  end if;

  select count(*) into v_card_count from jsonb_object_keys(new.cards);
  if v_card_count < 1 or v_card_count > 32 then
    raise exception 'nombre de cartes invalide' using errcode = '22023';
  end if;

  for v_key in select jsonb_object_keys(new.cards) loop
    if not (v_key = any(allowed_cards)) then
      raise exception 'identifiant de carte invalide' using errcode = '22023';
    end if;
    v_card := new.cards -> v_key;
    if jsonb_typeof(v_card) <> 'object' then
      raise exception 'carte invalide' using errcode = '22023';
    end if;
    if exists (
      select 1
        from jsonb_object_keys(v_card) as fields(field_name)
       where fields.field_name not in ('name', 'image')
    ) then
      raise exception 'champ de carte invalide' using errcode = '22023';
    end if;

    v_name_json := v_card -> 'name';
    if v_name_json is not null and jsonb_typeof(v_name_json) <> 'null' then
      if jsonb_typeof(v_name_json) <> 'string' then
        raise exception 'nom de carte invalide' using errcode = '22023';
      end if;
      v_name := v_name_json #>> '{}';
      if char_length(v_name) > 24 then
        raise exception 'nom de carte trop long' using errcode = '22023';
      end if;
    else
      v_name := '';
    end if;

    v_image_json := v_card -> 'image';
    if v_image_json is not null and jsonb_typeof(v_image_json) <> 'null' then
      if jsonb_typeof(v_image_json) <> 'string' then
        raise exception 'image de carte invalide' using errcode = '22023';
      end if;
      v_image := v_image_json #>> '{}';
      if char_length(v_image) > 30000 then
        raise exception 'image de carte trop lourde' using errcode = '22023';
      end if;
      if v_image <> ''
         and v_image !~ '^data:image/(png|jpeg|webp|gif);base64,[A-Za-z0-9+/]+={0,2}$' then
        raise exception 'format image invalide' using errcode = '22023';
      end if;
    else
      v_image := '';
    end if;

    if btrim(v_name) = '' and v_image = '' then
      raise exception 'carte vide' using errcode = '22023';
    end if;
  end loop;

  if tg_op = 'INSERT' then
    perform pg_advisory_xact_lock(
      hashtext('custom_decks:' || new.user_id::text)
    );
    select count(*) into v_deck_count
      from public.custom_decks d
     where d.user_id = new.user_id;
    if v_deck_count >= 20 then
      raise exception '20 jeux personnalisés au maximum' using errcode = '54000';
    end if;
  end if;

  new.updated_at := now();
  return new;
end;
$$;

revoke all on function public.validate_custom_deck() from public, anon, authenticated;

drop trigger if exists validate_custom_deck on public.custom_decks;
create trigger validate_custom_deck
  before insert or update on public.custom_decks
  for each row execute function public.validate_custom_deck();

alter table public.custom_decks enable row level security;

drop policy if exists "custom_decks_select_own" on public.custom_decks;
create policy "custom_decks_select_own" on public.custom_decks
  for select to authenticated using ((select auth.uid()) = user_id);

drop policy if exists "custom_decks_insert_own" on public.custom_decks;
create policy "custom_decks_insert_own" on public.custom_decks
  for insert to authenticated with check ((select auth.uid()) = user_id);

drop policy if exists "custom_decks_update_own" on public.custom_decks;
create policy "custom_decks_update_own" on public.custom_decks
  for update to authenticated
  using ((select auth.uid()) = user_id)
  with check ((select auth.uid()) = user_id);

drop policy if exists "custom_decks_delete_own" on public.custom_decks;
create policy "custom_decks_delete_own" on public.custom_decks
  for delete to authenticated using ((select auth.uid()) = user_id);

revoke all on table public.custom_decks from anon, authenticated;
grant select, insert, update, delete on table public.custom_decks to authenticated;
