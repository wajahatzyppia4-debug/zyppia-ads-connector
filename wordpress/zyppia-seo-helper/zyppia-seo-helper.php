<?php
/**
 * Plugin Name: Zyppia SEO Helper
 * Description: Lets the Zyppia SEO connector read and change SEO titles, descriptions (of posts, pages, products, and categories and tags), focus keywords, canonicals, noindex and schema (Yoast SEO, Rank Math or none), and back up a page's content before it edits it, so every change can be undone.
 * Version: 1.2.0
 * Requires at least: 5.6
 * Requires PHP: 7.4
 * Author: Zyppia
 * License: GPLv2 or later
 *
 * Every route needs a logged-in user (the connector uses an Application Password) who can edit the post.
 * Connecting is one click: Claude gives a link to Tools > Zyppia SEO with the connector's address; an Editor or
 * Administrator clicks Approve, and this plugin makes an Application Password for them and sends it to the connector.
 * Nothing here runs for visitors except printing the page's JSON-LD schema, if one was set.
 */

if (!defined('ABSPATH')) {
	exit;
}

const ZYPPIA_SEO_VERSION = '1.2.0';
const ZYPPIA_SEO_SCHEMA_KEY = '_zyppia_schema';
const ZYPPIA_SEO_BACKUPS_KEY = '_zyppia_backups';
const ZYPPIA_SEO_MAX_BACKUPS = 10;

/** Which SEO plugin stores the fields: 'yoast', 'rankmath' or 'none' (then this plugin stores and prints them). */
function zyppia_seo_engine() {
	if (defined('WPSEO_VERSION')) {
		return 'yoast';
	}
	if (defined('RANK_MATH_VERSION')) {
		return 'rankmath';
	}
	return 'none';
}

/** Post meta keys per field and engine. */
function zyppia_seo_keys($engine) {
	if ($engine === 'yoast') {
		return array(
			'seo_title' => '_yoast_wpseo_title',
			'meta_description' => '_yoast_wpseo_metadesc',
			'focus_keyword' => '_yoast_wpseo_focuskw',
			'canonical' => '_yoast_wpseo_canonical',
			'noindex' => '_yoast_wpseo_meta-robots-noindex',
		);
	}
	if ($engine === 'rankmath') {
		return array(
			'seo_title' => 'rank_math_title',
			'meta_description' => 'rank_math_description',
			'focus_keyword' => 'rank_math_focus_keyword',
			'canonical' => 'rank_math_canonical_url',
			'noindex' => 'rank_math_robots',
		);
	}
	return array(
		'seo_title' => '_zyppia_title',
		'meta_description' => '_zyppia_description',
		'focus_keyword' => '_zyppia_focus_keyword',
		'canonical' => '_zyppia_canonical',
		'noindex' => '_zyppia_noindex',
	);
}

// ------------------------------------------------------------------ targets: posts and pages, or taxonomy terms

/**
 * A target is a post (numeric id) or a term ("term:<taxonomy>:<id>", e.g. a WooCommerce product category).
 * Returns array('kind' => 'post'|'term', 'ref' => ..., 'id' => int, 'tax' => ..., 'obj' => WP_Post|WP_Term) or null.
 */
function zyppia_seo_target($ref) {
	if (is_array($ref)) {
		return $ref;
	}
	if (is_string($ref) && strpos($ref, 'term:') === 0) {
		$parts = explode(':', $ref, 3);
		if (count($parts) !== 3) {
			return null;
		}
		$term = get_term((int) $parts[2], $parts[1]);
		if (!$term || is_wp_error($term)) {
			return null;
		}
		return array('kind' => 'term', 'ref' => 'term:' . $term->taxonomy . ':' . $term->term_id, 'id' => (int) $term->term_id,
			'tax' => $term->taxonomy, 'obj' => $term);
	}
	$post = get_post((int) $ref);
	return $post ? array('kind' => 'post', 'ref' => $post->ID, 'id' => $post->ID, 'tax' => null, 'obj' => $post) : null;
}

function zyppia_meta_get($t, $key) {
	return $t['kind'] === 'term' ? get_term_meta($t['id'], $key, true) : get_post_meta($t['id'], $key, true);
}

function zyppia_meta_set($t, $key, $value) {
	return $t['kind'] === 'term' ? update_term_meta($t['id'], $key, $value) : update_post_meta($t['id'], $key, $value);
}

function zyppia_meta_del($t, $key) {
	return $t['kind'] === 'term' ? delete_term_meta($t['id'], $key) : delete_post_meta($t['id'], $key);
}

/** Yoast keeps term SEO fields in one option, not in term meta. */
const ZYPPIA_YOAST_TERM_KEYS = array('seo_title' => 'wpseo_title', 'meta_description' => 'wpseo_desc',
	'focus_keyword' => 'wpseo_focuskw', 'canonical' => 'wpseo_canonical', 'noindex' => 'wpseo_noindex');

function zyppia_seo_read($ref) {
	$t = zyppia_seo_target($ref);
	$engine = zyppia_seo_engine();
	$out = array();
	if ($t && $t['kind'] === 'term' && $engine === 'yoast') {
		$all = get_option('wpseo_taxonomy_meta');
		$row = is_array($all) && isset($all[$t['tax']][$t['id']]) ? $all[$t['tax']][$t['id']] : array();
		foreach (ZYPPIA_YOAST_TERM_KEYS as $field => $key) {
			$value = isset($row[$key]) ? $row[$key] : '';
			$out[$field] = $field === 'noindex' ? ($value === 'noindex') : $value;
		}
	} else {
		foreach (zyppia_seo_keys($engine) as $field => $key) {
			$value = $t ? zyppia_meta_get($t, $key) : '';
			if ($field === 'noindex') {
				$value = $engine === 'rankmath' ? (is_array($value) && in_array('noindex', $value, true)) : ((string) $value === '1');
			}
			$out[$field] = $value;
		}
	}
	$out['schema'] = $t ? zyppia_meta_get($t, ZYPPIA_SEO_SCHEMA_KEY) : '';
	return $out;
}

function zyppia_seo_write($ref, $fields) {
	$t = zyppia_seo_target($ref);
	if (!$t) {
		return;
	}
	$engine = zyppia_seo_engine();
	$keys = zyppia_seo_keys($engine);
	$yoast_term = $t['kind'] === 'term' && $engine === 'yoast';
	$all = $yoast_term ? get_option('wpseo_taxonomy_meta') : null;
	$all = is_array($all) ? $all : array();
	foreach ($fields as $field => $value) {
		if ($field === 'schema') {
			if ($value === '' || $value === null) {
				zyppia_meta_del($t, ZYPPIA_SEO_SCHEMA_KEY);
			} else {
				zyppia_meta_set($t, ZYPPIA_SEO_SCHEMA_KEY, wp_slash((string) $value));
			}
			continue;
		}
		if ($yoast_term) {
			if (!isset(ZYPPIA_YOAST_TERM_KEYS[$field])) {
				continue;
			}
			$key = ZYPPIA_YOAST_TERM_KEYS[$field];
			if ($field === 'noindex') {
				$value = $value ? 'noindex' : '';
			} elseif ($value !== '' && $value !== null) {
				$value = sanitize_text_field((string) $value);
			}
			if ($value === '' || $value === null) {
				unset($all[$t['tax']][$t['id']][$key]);
			} else {
				$all[$t['tax']][$t['id']][$key] = $value;
			}
			continue;
		}
		if (!isset($keys[$field])) {
			continue;
		}
		$key = $keys[$field];
		if ($field === 'noindex') {
			$on = (bool) $value;
			if ($engine === 'rankmath') {
				$robots = zyppia_meta_get($t, $key);
				$robots = is_array($robots) ? array_values(array_diff($robots, array('noindex', 'index'))) : array();
				$robots[] = $on ? 'noindex' : 'index';
				zyppia_meta_set($t, $key, $robots);
			} elseif ($on) {
				zyppia_meta_set($t, $key, '1');
			} else {
				zyppia_meta_del($t, $key);
			}
			continue;
		}
		if ($value === '' || $value === null) {
			zyppia_meta_del($t, $key);
		} else {
			zyppia_meta_set($t, $key, wp_slash(sanitize_text_field((string) $value)));
		}
	}
	if ($yoast_term) {
		update_option('wpseo_taxonomy_meta', $all);
		// Saving the term (with no changes) lets Yoast refresh its stored copy of the term's SEO data.
		wp_update_term($t['id'], $t['tax'], array());
	}
}

function zyppia_seo_post_or_error($ref) {
	$t = zyppia_seo_target($ref);
	if (!$t) {
		return new WP_Error('zyppia_not_found', 'No post, page or category with that ID.', array('status' => 404));
	}
	$can = $t['kind'] === 'term' ? current_user_can('edit_term', $t['id']) : current_user_can('edit_post', $t['id']);
	if (!$can) {
		return new WP_Error('zyppia_forbidden', 'This WordPress user cannot edit that page.', array('status' => 403));
	}
	return $t;
}

/** Text fields a target can have edited: a post's content; a term's description plus long text a theme keeps in term meta. */
function zyppia_seo_fields($t) {
	if ($t['kind'] === 'post') {
		return array('content');
	}
	$fields = array('description');
	$meta = get_term_meta($t['id']);
	foreach (is_array($meta) ? $meta : array() as $key => $values) {
		$v = is_array($values) ? reset($values) : $values;
		if (!is_string($v) || strlen($v) < 80 || strpos($v, ' ') === false || is_serialized($v)) {
			continue;
		}
		if (preg_match('/^(_zyppia|rank_math|_yoast|wpseo|_wp_|thumbnail|order|display_type|product_count)/', $key)) {
			continue;
		}
		$fields[] = $key;
	}
	return $fields;
}

function zyppia_content_get($t, $field) {
	if ($t['kind'] === 'post') {
		return $t['obj']->post_content;
	}
	return $field === 'description' ? (string) $t['obj']->description : (string) get_term_meta($t['id'], $field, true);
}

function zyppia_content_set($t, $field, $value) {
	if ($t['kind'] === 'post') {
		return wp_update_post(wp_slash(array('ID' => $t['id'], 'post_content' => $value)), true);
	}
	if ($field === 'description') {
		$r = wp_update_term($t['id'], $t['tax'], wp_slash(array('description' => $value)));
		return is_wp_error($r) ? $r : $t['id'];
	}
	update_term_meta($t['id'], $field, wp_slash($value));
	return $t['id'];
}

function zyppia_seo_describe($t, $with_content, $field = null) {
	$fields = zyppia_seo_fields($t);
	$field = $field && in_array($field, $fields, true) ? $field : $fields[0];
	$content = zyppia_content_get($t, $field);
	if ($t['kind'] === 'term') {
		$term = $t['obj'];
		$out = array(
			'id' => $t['ref'],
			'kind' => 'term',
			'type' => $term->taxonomy,
			'rest_base' => null,
			'status' => 'publish',
			'title' => $term->name,
			'link' => get_term_link($term),
			'modified' => null,
			'block_editor' => false,
			'builder' => null,
		);
	} else {
		$post = $t['obj'];
		$type = get_post_type_object($post->post_type);
		$out = array(
			'id' => $post->ID,
			'kind' => 'post',
			'type' => $post->post_type,
			'rest_base' => $type && $type->rest_base ? $type->rest_base : $post->post_type,
			'status' => $post->post_status,
			'title' => get_the_title($post),
			'link' => get_permalink($post),
			'modified' => $post->post_modified_gmt,
			'block_editor' => function_exists('has_blocks') && has_blocks($post->post_content),
			'builder' => zyppia_seo_builder($post->ID),
		);
	}
	$out += array(
		'content_field' => $field,
		'content_fields' => $fields,
		'content_md5' => md5($content),
		'content_length' => strlen($content),
		'seo' => zyppia_seo_read($t),
		'seo_engine' => zyppia_seo_engine(),
	);
	if ($with_content) {
		$out['content'] = $content;
	}
	return $out;
}

/** Page builders keep the visible text outside post_content, so content edits would not show. */
function zyppia_seo_builder($post_id) {
	if (get_post_meta($post_id, '_elementor_edit_mode', true) === 'builder') {
		return 'elementor';
	}
	if (get_post_meta($post_id, '_et_pb_use_builder', true) === 'on') {
		return 'divi';
	}
	if (get_post_meta($post_id, '_fl_builder_enabled', true)) {
		return 'beaver';
	}
	return null;
}

/** A category, tag or other public taxonomy archive at this address, as a target reference. */
function zyppia_seo_term_ref_for_url($url) {
	$path = trim((string) wp_parse_url($url, PHP_URL_PATH), '/');
	if ($path === '') {
		return null;
	}
	$slug = basename($path);
	$want = untrailingslashit(strtok($url, '?#'));
	foreach (get_taxonomies(array('public' => true), 'names') as $tax) {
		$term = get_term_by('slug', $slug, $tax);
		if (!$term) {
			continue;
		}
		$link = get_term_link($term);
		if (!is_wp_error($link) && untrailingslashit($link) === $want) {
			return 'term:' . $tax . ':' . $term->term_id;
		}
	}
	return null;
}

add_action('rest_api_init', function () {
	$ns = 'zyppia-seo/v1';
	$can_edit = function () {
		return current_user_can('edit_posts');
	};

	register_rest_route($ns, '/status', array(
		'methods' => 'GET',
		'permission_callback' => $can_edit,
		'callback' => function () {
			$user = wp_get_current_user();
			return array(
				'helper_version' => ZYPPIA_SEO_VERSION,
				'wordpress' => get_bloginfo('version'),
				'site' => home_url('/'),
				'seo_engine' => zyppia_seo_engine(),
				'user' => $user->user_login,
				'can_publish' => current_user_can('publish_posts'),
				'can_edit_pages' => current_user_can('edit_pages'),
				'can_edit_categories' => current_user_can('manage_categories') || current_user_can('manage_product_terms'),
			);
		},
	));

	register_rest_route($ns, '/resolve', array(
		'methods' => 'GET',
		'permission_callback' => $can_edit,
		'callback' => function (WP_REST_Request $req) {
			$url = (string) $req->get_param('url');
			$ref = $req->get_param('id');
			if (!$ref && $url) {
				$ref = url_to_postid($url);
				if (!$ref && untrailingslashit(home_url()) === untrailingslashit($url)) {
					$ref = (int) get_option('page_on_front');
				}
				if (!$ref) {
					$ref = zyppia_seo_term_ref_for_url($url);
				}
			}
			if (!$ref) {
				return new WP_Error('zyppia_not_found', 'That address is not a post, page, product, category or tag on '
					. 'this site (the blog index, author and date archives cannot be edited here).', array('status' => 404));
			}
			$t = zyppia_seo_post_or_error($ref);
			if (is_wp_error($t)) {
				return $t;
			}
			return zyppia_seo_describe($t, (bool) $req->get_param('content'), $req->get_param('field'));
		},
	));

	// Set SEO fields; answers with the values they had before, which is what undo puts back.
	register_rest_route($ns, '/seo', array(
		'methods' => 'POST',
		'permission_callback' => $can_edit,
		'callback' => function (WP_REST_Request $req) {
			$t = zyppia_seo_post_or_error($req->get_param('id'));
			if (is_wp_error($t)) {
				return $t;
			}
			$before = zyppia_seo_read($t);
			$fields = array();
			foreach (array('seo_title', 'meta_description', 'focus_keyword', 'canonical', 'noindex', 'schema') as $f) {
				if ($req->has_param($f)) {
					$fields[$f] = $req->get_param($f);
				}
			}
			zyppia_seo_write($t, $fields);
			$previous = array_intersect_key($before, $fields);
			return array('id' => $t['ref'], 'previous' => $previous, 'now' => array_intersect_key(zyppia_seo_read($t), $fields));
		},
	));

	// Replace a text field after backing up the current one. Refuses if it changed since the preview.
	register_rest_route($ns, '/content', array(
		'methods' => 'POST',
		'permission_callback' => $can_edit,
		'callback' => function (WP_REST_Request $req) {
			$t = zyppia_seo_post_or_error($req->get_param('id'));
			if (is_wp_error($t)) {
				return $t;
			}
			$fields = zyppia_seo_fields($t);
			$field = $req->get_param('field') ? (string) $req->get_param('field') : $fields[0];
			if (!in_array($field, $fields, true)) {
				return new WP_Error('zyppia_bad_field', 'That text field cannot be edited here.', array('status' => 400));
			}
			$current = zyppia_content_get($t, $field);
			$expect = (string) $req->get_param('expect_md5');
			if ($expect && $expect !== md5($current)) {
				return new WP_Error('zyppia_changed', 'The page was edited since the preview. Preview the change again.',
					array('status' => 409));
			}
			$backups = zyppia_meta_get($t, ZYPPIA_SEO_BACKUPS_KEY);
			$backups = is_array($backups) ? $backups : array();
			$key = gmdate('YmdHis') . '-' . wp_generate_password(6, false);
			$backups[$key] = $t['kind'] === 'post' ? $current : array('field' => $field, 'content' => $current);
			while (count($backups) > ZYPPIA_SEO_MAX_BACKUPS) {
				array_shift($backups);
			}
			zyppia_meta_set($t, ZYPPIA_SEO_BACKUPS_KEY, wp_slash($backups));
			$result = zyppia_content_set($t, $field, (string) $req->get_param('content'));
			if (is_wp_error($result)) {
				return $result;
			}
			$t = zyppia_seo_target($t['ref']);
			return array('id' => $t['ref'], 'field' => $field, 'backup_key' => $key, 'content_md5' => md5(zyppia_content_get($t, $field)));
		},
	));

	register_rest_route($ns, '/restore', array(
		'methods' => 'POST',
		'permission_callback' => $can_edit,
		'callback' => function (WP_REST_Request $req) {
			$t = zyppia_seo_post_or_error($req->get_param('id'));
			if (is_wp_error($t)) {
				return $t;
			}
			$backups = zyppia_meta_get($t, ZYPPIA_SEO_BACKUPS_KEY);
			$key = (string) $req->get_param('backup_key');
			if (!is_array($backups) || !isset($backups[$key])) {
				return new WP_Error('zyppia_no_backup', 'That backup is gone (only the last 10 are kept).', array('status' => 404));
			}
			$b = $backups[$key];
			$field = is_array($b) ? $b['field'] : 'content';
			$result = zyppia_content_set($t, $field, is_array($b) ? $b['content'] : $b);
			if (is_wp_error($result)) {
				return $result;
			}
			return array('id' => $t['ref'], 'restored' => $key);
		},
	));
});

/** The post or term this front-end request shows, or null. */
function zyppia_seo_queried() {
	if (is_singular()) {
		return zyppia_seo_target(get_queried_object_id());
	}
	if (is_category() || is_tag() || is_tax()) {
		$term = get_queried_object();
		return $term && isset($term->taxonomy) ? zyppia_seo_target('term:' . $term->taxonomy . ':' . $term->term_id) : null;
	}
	return null;
}

// Print the schema when this plugin holds it, and the SEO fields when no SEO plugin is active.
add_action('wp_head', function () {
	$t = zyppia_seo_queried();
	if (!$t) {
		return;
	}
	$schema = zyppia_meta_get($t, ZYPPIA_SEO_SCHEMA_KEY);
	if ($schema) {
		$decoded = json_decode($schema, true);
		if ($decoded !== null) {
			echo "\n<script type=\"application/ld+json\">" . wp_json_encode($decoded, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE) . "</script>\n";
		}
	}
	if (zyppia_seo_engine() !== 'none') {
		return;
	}
	$fields = zyppia_seo_read($t);
	if ($fields['meta_description']) {
		echo '<meta name="description" content="' . esc_attr($fields['meta_description']) . "\">\n";
	}
	if ($fields['canonical']) {
		echo '<link rel="canonical" href="' . esc_url($fields['canonical']) . "\">\n";
	}
	if ($fields['noindex']) {
		echo "<meta name=\"robots\" content=\"noindex, follow\">\n";
	}
}, 1);

add_filter('pre_get_document_title', function ($title) {
	if (zyppia_seo_engine() !== 'none') {
		return $title;
	}
	$t = zyppia_seo_queried();
	$custom = $t ? zyppia_meta_get($t, '_zyppia_title') : '';
	return $custom ? $custom : $title;
}, 20);

// Core prints its own canonical on single pages; skip it when this plugin prints one.
add_action('wp', function () {
	if (zyppia_seo_engine() === 'none' && is_singular() && get_post_meta(get_queried_object_id(), '_zyppia_canonical', true)) {
		remove_action('wp_head', 'rel_canonical');
	}
});

// ------------------------------------------------------------------ one-click connect (Tools > Zyppia SEO)

const ZYPPIA_SEO_APP_NAME = 'Zyppia SEO';

/** Only a Zyppia SEO connector on Google Cloud Run may receive a login (filter zyppia_seo_allowed_connector to change). */
function zyppia_seo_connector_ok($url) {
	$p = wp_parse_url($url);
	$ok = $p && ($p['scheme'] ?? '') === 'https' && empty($p['user']) && empty($p['port'])
		&& preg_match('/^zyppia-seo-connector[a-z0-9-]*\.([a-z0-9-]+\.)*run\.app$/', strtolower($p['host'] ?? ''));
	return (bool) apply_filters('zyppia_seo_allowed_connector', $ok, $url);
}

/** The login the connector should use: the user name, or the email when the name has a space. */
function zyppia_seo_login($user) {
	return preg_match('/\s/', $user->user_login) ? $user->user_email : $user->user_login;
}

function zyppia_seo_connect($connector, $state) {
	$user = wp_get_current_user();
	if (!class_exists('WP_Application_Passwords') || !wp_is_application_passwords_available_for_user($user)) {
		return new WP_Error('no_app_passwords', 'Application Passwords are turned off on this site (often by a security plugin, or the site is not on https). Turn them on and try again.');
	}
	$made = WP_Application_Passwords::create_new_application_password($user->ID, array('name' => ZYPPIA_SEO_APP_NAME));
	if (is_wp_error($made)) {
		return $made;
	}
	list($password, $item) = $made;
	$resp = wp_remote_post(untrailingslashit($connector) . '/wp/connect', array(
		'timeout' => 45,
		'redirection' => 0,
		'headers' => array('Content-Type' => 'application/json'),
		'body' => wp_json_encode(array(
			'state' => $state,
			'site_url' => untrailingslashit(home_url()),
			'login' => zyppia_seo_login($user),
			'password' => $password,
			'helper_version' => ZYPPIA_SEO_VERSION,
		)),
	));
	$body = is_wp_error($resp) ? null : json_decode(wp_remote_retrieve_body($resp), true);
	if (!is_array($body) || empty($body['ok'])) {
		WP_Application_Passwords::delete_application_password($user->ID, $item['uuid']);
		$msg = is_wp_error($resp) ? $resp->get_error_message() : ($body['message'] ?? ('The connector answered ' . wp_remote_retrieve_response_code($resp) . '.'));
		return new WP_Error('connect_failed', $msg);
	}
	// Approving again replaces the old login: remove this user's older Zyppia SEO passwords.
	foreach (WP_Application_Passwords::get_user_application_passwords($user->ID) as $old) {
		if ($old['name'] === ZYPPIA_SEO_APP_NAME && $old['uuid'] !== $item['uuid']) {
			WP_Application_Passwords::delete_application_password($user->ID, $old['uuid']);
		}
	}
	return $body;
}

function zyppia_seo_connect_page() {
	if (!current_user_can('edit_others_posts')) {
		wp_die('You need to be an Editor or Administrator to connect Zyppia SEO.');
	}
	$connector = isset($_REQUEST['connector']) ? esc_url_raw(wp_unslash($_REQUEST['connector'])) : '';
	$state = isset($_REQUEST['state']) ? sanitize_text_field(wp_unslash($_REQUEST['state'])) : '';
	echo '<div class="wrap"><h1>Zyppia SEO</h1>';
	if ($_SERVER['REQUEST_METHOD'] === 'POST') {
		check_admin_referer('zyppia_seo_connect');
		$result = zyppia_seo_connector_ok($connector) && $state ? zyppia_seo_connect($connector, $state)
			: new WP_Error('bad_link', 'This link is not from a Zyppia SEO connector.');
		if (is_wp_error($result)) {
			echo '<div class="notice notice-error"><p><strong>Not connected.</strong> ' . esc_html($result->get_error_message()) . '</p></div>';
		} else {
			echo '<div class="notice notice-success"><p><strong>' . esc_html(home_url()) . ' is connected to Zyppia SEO.</strong> ' . esc_html($result['message'] ?? '') . '</p></div>';
			echo '<p>Claude can now preview SEO fixes here. Nothing changes on this site until you say yes in Claude, and every change can be undone for 7 days. To disconnect, revoke the &ldquo;' . esc_html(ZYPPIA_SEO_APP_NAME) . '&rdquo; Application Password in <a href="' . esc_url(admin_url('profile.php#application-passwords-section')) . '">your profile</a>.</p>';
		}
		echo '</div>';
		return;
	}
	if (!$connector || !$state) {
		echo '<p>Version ' . esc_html(ZYPPIA_SEO_VERSION) . ', SEO fields stored in: <strong>' . esc_html(zyppia_seo_engine()) . '</strong>.</p>';
		echo '<p>To connect this site, ask Claude (Zyppia SEO): <em>&ldquo;Connect ' . esc_html(wp_parse_url(home_url(), PHP_URL_HOST)) . '&rdquo;</em> and open the link it gives you.</p></div>';
		return;
	}
	if (!zyppia_seo_connector_ok($connector)) {
		echo '<div class="notice notice-error"><p>This link does not point to a Zyppia SEO connector, so it was ignored.</p></div></div>';
		return;
	}
	$user = wp_get_current_user();
	echo '<p>Connect <strong>' . esc_html(home_url()) . '</strong> to the Zyppia SEO connector at <code>' . esc_html(wp_parse_url($connector, PHP_URL_HOST)) . '</code>?</p>';
	echo '<p>This makes an Application Password called &ldquo;' . esc_html(ZYPPIA_SEO_APP_NAME) . '&rdquo; for your user (<strong>' . esc_html($user->user_login) . '</strong>) and sends it only to that address. Changes are made as you, only after a yes in Claude, and can be undone.</p>';
	echo '<form method="post">';
	wp_nonce_field('zyppia_seo_connect');
	echo '<input type="hidden" name="connector" value="' . esc_attr($connector) . '">';
	echo '<input type="hidden" name="state" value="' . esc_attr($state) . '">';
	submit_button('Approve', 'primary', 'submit', false);
	echo '</form></div>';
}

add_action('admin_menu', function () {
	add_management_page('Zyppia SEO', 'Zyppia SEO', 'edit_others_posts', 'zyppia-seo-connect', 'zyppia_seo_connect_page');
});

add_filter('plugin_action_links_' . plugin_basename(__FILE__), function ($links) {
	array_unshift($links, '<a href="' . esc_url(admin_url('tools.php?page=zyppia-seo-connect')) . '">Connect</a>');
	return $links;
});
