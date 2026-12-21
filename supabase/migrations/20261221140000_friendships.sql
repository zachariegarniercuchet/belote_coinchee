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

-- La recherche d'amis s'appuie sur le pseudo unique de public.players.
-- Création idempotente : la table manquait dans la base courante (où seuls
-- des comptes Google sans pseudo existaient), alors que le trigger
-- handle_new_user et username_available la supposent présente.
create table if not exists public.players (
  id uuid primary key default gen_random_uuid(),
  username text unique not null,
  auth_user_id uuid references auth.users (id) on delete cascade,
  created_at timestamptz not null default now()
);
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
drop policy if exists "players_insert_own" on public.players;
revoke all on table public.players from anon, authenticated;
grant select on table public.players to authenticated;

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
-- Retourne found=false si aucun compte ne porte ce pseudo (ou compte Google
-- sans pseudo), sinon found, self, user_id, username, status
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
create or replace function public.friends_list()
returns table (
  friendship_id uuid,
  user_id uuid,
  username text,
  status text,
  direction text,
  created_at timestamptz
)
language sql
stable
security definer
set search_path = ''
as $$
  select f.id,
         case when f.requester_id = (select auth.uid())
              then f.addressee_id else f.requester_id end,
         p.username,
         f.status,
         case when f.requester_id = (select auth.uid())
              then 'out' else 'in' end,
         f.created_at
    from public.friendships f
    join public.players p
      on p.auth_user_id = case when f.requester_id = (select auth.uid())
                               then f.addressee_id else f.requester_id end
   where (select auth.uid()) in (f.requester_id, f.addressee_id)
   order by f.status desc, lower(p.username);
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
