<?php
/**
 * Plugin Name: Zyppia SEO Helper
 * Description: Lets the Zyppia SEO connector read and change SEO titles, descriptions, focus keywords, canonicals, noindex and schema (Yoast SEO, Rank Math or none), and back up a page's content before it edits it, so every change can be undone.
 * Version: 1.1.0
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

const ZYPPIA_SEO_VERSION = '1.1.0';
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

function zyppia_seo_read($post_id) {
	$engine = zyppia_seo_engine();
	$out = array();
	foreach (zyppia_seo_keys($engine) as $field => $key) {
		$value = get_post_meta($post_id, $key, true);
		if ($field === 'noindex') {
			if ($engine === 'yoast') {
				$value = ((string) $value === '1');
			} elseif ($engine === 'rankmath') {
				$value = is_array($value) && in_array('noindex', $value, true);
			} else {
				$value = ((string) $value === '1');
			}
		}
		$out[$field] = $value;
	}
	$out['schema'] = get_post_meta($post_id, ZYPPIA_SEO_SCHEMA_KEY, true);
	return $out;
}

function zyppia_seo_write($post_id, $fields) {
	$engine = zyppia_seo_engine();
	$keys = zyppia_seo_keys($engine);
	foreach ($fields as $field => $value) {
		if ($field === 'schema') {
			if ($value === '' || $value === null) {
				delete_post_meta($post_id, ZYPPIA_SEO_SCHEMA_KEY);
			} else {
				update_post_meta($post_id, ZYPPIA_SEO_SCHEMA_KEY, wp_slash((string) $value));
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
				$robots = get_post_meta($post_id, $key, true);
				$robots = is_array($robots) ? array_values(array_diff($robots, array('noindex', 'index'))) : array();
				$robots[] = $on ? 'noindex' : 'index';
				update_post_meta($post_id, $key, $robots);
			} elseif ($on) {
				update_post_meta($post_id, $key, '1');
			} else {
				delete_post_meta($post_id, $key);
			}
			continue;
		}
		if ($value === '' || $value === null) {
			delete_post_meta($post_id, $key);
		} else {
			update_post_meta($post_id, $key, wp_slash(sanitize_text_field((string) $value)));
		}
	}
}

function zyppia_seo_post_or_error($id) {
	$post = get_post((int) $id);
	if (!$post) {
		return new WP_Error('zyppia_not_found', 'No post or page with that ID.', array('status' => 404));
	}
	if (!current_user_can('edit_post', $post->ID)) {
		return new WP_Error('zyppia_forbidden', 'This WordPress user cannot edit that page.', array('status' => 403));
	}
	return $post;
}

function zyppia_seo_describe($post, $with_content) {
	$type = get_post_type_object($post->post_type);
	$out = array(
		'id' => $post->ID,
		'type' => $post->post_type,
		'rest_base' => $type && $type->rest_base ? $type->rest_base : $post->post_type,
		'status' => $post->post_status,
		'title' => get_the_title($post),
		'link' => get_permalink($post),
		'modified' => $post->post_modified_gmt,
		'content_md5' => md5($post->post_content),
		'content_length' => strlen($post->post_content),
		'block_editor' => function_exists('has_blocks') && has_blocks($post->post_content),
		'builder' => zyppia_seo_builder($post->ID),
		'seo' => zyppia_seo_read($post->ID),
		'seo_engine' => zyppia_seo_engine(),
	);
	if ($with_content) {
		$out['content'] = $post->post_content;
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
			);
		},
	));

	register_rest_route($ns, '/resolve', array(
		'methods' => 'GET',
		'permission_callback' => $can_edit,
		'callback' => function (WP_REST_Request $req) {
			$url = (string) $req->get_param('url');
			$id = (int) $req->get_param('id');
			if (!$id && $url) {
				$id = url_to_postid($url);
				if (!$id && untrailingslashit(home_url()) === untrailingslashit($url)) {
					$id = (int) get_option('page_on_front');
				}
			}
			if (!$id) {
				return new WP_Error('zyppia_not_found', 'That address is not a post or page on this site (archives, '
					. 'categories and the blog index cannot be edited here).', array('status' => 404));
			}
			$post = zyppia_seo_post_or_error($id);
			if (is_wp_error($post)) {
				return $post;
			}
			return zyppia_seo_describe($post, (bool) $req->get_param('content'));
		},
	));

	// Set SEO fields; answers with the values they had before, which is what undo puts back.
	register_rest_route($ns, '/seo', array(
		'methods' => 'POST',
		'permission_callback' => $can_edit,
		'callback' => function (WP_REST_Request $req) {
			$post = zyppia_seo_post_or_error($req->get_param('id'));
			if (is_wp_error($post)) {
				return $post;
			}
			$before = zyppia_seo_read($post->ID);
			$fields = array();
			foreach (array('seo_title', 'meta_description', 'focus_keyword', 'canonical', 'noindex', 'schema') as $f) {
				if ($req->has_param($f)) {
					$fields[$f] = $req->get_param($f);
				}
			}
			zyppia_seo_write($post->ID, $fields);
			$previous = array_intersect_key($before, $fields);
			return array('id' => $post->ID, 'previous' => $previous, 'now' => array_intersect_key(zyppia_seo_read($post->ID), $fields));
		},
	));

	// Replace a post's content after backing up the current one. Refuses if the content changed since the preview.
	register_rest_route($ns, '/content', array(
		'methods' => 'POST',
		'permission_callback' => $can_edit,
		'callback' => function (WP_REST_Request $req) {
			$post = zyppia_seo_post_or_error($req->get_param('id'));
			if (is_wp_error($post)) {
				return $post;
			}
			$expect = (string) $req->get_param('expect_md5');
			if ($expect && $expect !== md5($post->post_content)) {
				return new WP_Error('zyppia_changed', 'The page was edited since the preview. Preview the change again.',
					array('status' => 409));
			}
			$backups = get_post_meta($post->ID, ZYPPIA_SEO_BACKUPS_KEY, true);
			$backups = is_array($backups) ? $backups : array();
			$key = gmdate('YmdHis') . '-' . wp_generate_password(6, false);
			$backups[$key] = $post->post_content;
			while (count($backups) > ZYPPIA_SEO_MAX_BACKUPS) {
				array_shift($backups);
			}
			update_post_meta($post->ID, ZYPPIA_SEO_BACKUPS_KEY, wp_slash($backups));
			$result = wp_update_post(wp_slash(array('ID' => $post->ID, 'post_content' => (string) $req->get_param('content'))), true);
			if (is_wp_error($result)) {
				return $result;
			}
			return array('id' => $post->ID, 'backup_key' => $key, 'content_md5' => md5(get_post($post->ID)->post_content));
		},
	));

	register_rest_route($ns, '/restore', array(
		'methods' => 'POST',
		'permission_callback' => $can_edit,
		'callback' => function (WP_REST_Request $req) {
			$post = zyppia_seo_post_or_error($req->get_param('id'));
			if (is_wp_error($post)) {
				return $post;
			}
			$backups = get_post_meta($post->ID, ZYPPIA_SEO_BACKUPS_KEY, true);
			$key = (string) $req->get_param('backup_key');
			if (!is_array($backups) || !isset($backups[$key])) {
				return new WP_Error('zyppia_no_backup', 'That backup is gone (only the last 10 are kept).', array('status' => 404));
			}
			$result = wp_update_post(wp_slash(array('ID' => $post->ID, 'post_content' => $backups[$key])), true);
			if (is_wp_error($result)) {
				return $result;
			}
			return array('id' => $post->ID, 'restored' => $key);
		},
	));
});

// Print a page's schema when this plugin holds it, and the SEO fields when no SEO plugin is active.
add_action('wp_head', function () {
	if (!is_singular()) {
		return;
	}
	$id = get_queried_object_id();
	$schema = get_post_meta($id, ZYPPIA_SEO_SCHEMA_KEY, true);
	if ($schema) {
		$decoded = json_decode($schema, true);
		if ($decoded !== null) {
			echo "\n<script type=\"application/ld+json\">" . wp_json_encode($decoded, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE) . "</script>\n";
		}
	}
	if (zyppia_seo_engine() !== 'none') {
		return;
	}
	$fields = zyppia_seo_read($id);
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
	if (zyppia_seo_engine() !== 'none' || !is_singular()) {
		return $title;
	}
	$custom = get_post_meta(get_queried_object_id(), '_zyppia_title', true);
	return $custom ? $custom : $title;
}, 20);

// Core prints its own canonical; skip it when this plugin prints one.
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
