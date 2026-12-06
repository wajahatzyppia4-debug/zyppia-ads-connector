<?php
// Exercises wordpress/zyppia-seo-helper with a tiny fake WordPress (no database). Run by tests/test_wordpress.py:
//   php run_helper.php <engine: yoast|rankmath|none>
// Prints one JSON object with what each route answered.

$engine = $argv[1] ?? 'none';
if ($engine === 'yoast') {
	define('WPSEO_VERSION', '25.0');
} elseif ($engine === 'rankmath') {
	define('RANK_MATH_VERSION', '1.0.250');
}
define('ABSPATH', __DIR__);

class WP_Error {
	public $code; public $message; public $data;
	function __construct($code, $message, $data = array()) { $this->code = $code; $this->message = $message; $this->data = $data; }
}
class WP_REST_Request {
	private $p;
	function __construct($p) { $this->p = $p; }
	function get_param($k) { return $this->p[$k] ?? null; }
	function has_param($k) { return array_key_exists($k, $this->p); }
}
class WP_User { public $ID = 3; public $user_login = 'editor'; public $user_email = 'ed@dxbtravel.com'; }
class WP_Application_Passwords {
	static $items = array(array('name' => 'Zyppia SEO', 'uuid' => 'old')); static $n = 0;
	static function create_new_application_password($uid, $args) { self::$n++; $item = array('name' => $args['name'], 'uuid' => 'new' . self::$n); self::$items[] = $item; return array('abcdEFGHijklMNOPqrstUVWX', $item); }
	static function delete_application_password($uid, $uuid) { self::$items = array_values(array_filter(self::$items, function ($i) use ($uuid) { return $i['uuid'] !== $uuid; })); return true; }
	static function get_user_application_passwords($uid) { return self::$items; }
}

$META = array();
$POSTS = array(
	7 => (object) array('ID' => 7, 'post_type' => 'page', 'post_status' => 'publish', 'post_title' => 'Desert Safari',
		'post_content' => '<p>Book a desert safari today.</p>', 'post_modified_gmt' => '2026-11-01 10:00:00'),
);
$TERMS = array(12 => (object) array('term_id' => 12, 'term_taxonomy_id' => 112, 'taxonomy' => 'product_cat', 'slug' => 'tote',
	'name' => 'Tote', 'description' => '<p>A tote bag is a large open bag.</p>'));
$TERM_META = array(12 => array('bottom_description' => array('<p>Why are tote bags so popular in Pakistan? They are easy to carry and look great.</p>'),
	'order' => array('3'), 'thumbnail_id' => array('55')));
$OPTIONS = array();
$TERM_UPDATES = 0;
$ACTIONS = array();
$ROUTES = array();
$CAN = true;

function add_action($hook, $fn, $prio = 10) { global $ACTIONS; $ACTIONS[$hook][] = $fn; }
function add_filter($hook, $fn, $prio = 10) { add_action($hook, $fn, $prio); }
function register_rest_route($ns, $route, $args) { global $ROUTES; $ROUTES[$route] = $args; }
function current_user_can($cap, $id = null) { global $CAN; return $CAN; }
function get_post($id) { global $POSTS; return $POSTS[(int) $id] ?? null; }
function get_post_meta($id, $key, $single) { global $META; return $META[$id][$key] ?? ''; }
function update_post_meta($id, $key, $value) { global $META; $META[$id][$key] = $value; return true; }
function delete_post_meta($id, $key) { global $META; unset($META[$id][$key]); return true; }
function wp_slash($v) { return $v; }
function sanitize_text_field($v) { return trim(strip_tags($v)); }
function is_wp_error($v) { return $v instanceof WP_Error; }
function get_post_type_object($t) { return (object) array('rest_base' => $t === 'page' ? 'pages' : 'posts'); }
function get_the_title($p) { return $p->post_title; }
function get_permalink($p) { return 'https://dxbtravel.com/desert-safari/'; }
function has_blocks($c) { return strpos($c, '<!-- wp:') !== false; }
function wp_generate_password($n, $s) { return substr(md5((string) mt_rand()), 0, $n); }
function url_to_postid($u) { return strpos($u, 'desert-safari') !== false ? 7 : 0; }
function home_url($p = '') { return 'https://dxbtravel.com' . $p; }
function untrailingslashit($s) { return rtrim($s, '/'); }
function get_option($k) { global $OPTIONS; return $OPTIONS[$k] ?? 0; }
function update_option($k, $v) { global $OPTIONS; $OPTIONS[$k] = $v; return true; }
function get_term($id, $tax = '') { global $TERMS; $t = $TERMS[(int) $id] ?? null; return $t && (!$tax || $t->taxonomy === $tax) ? $t : null; }
function get_term_by($f, $v, $tax) { global $TERMS; foreach ($TERMS as $t) { if ($t->slug === $v && $t->taxonomy === $tax) return $t; } return false; }
function get_term_link($t) { return 'https://dxbtravel.com/bags/' . $t->slug . '/'; }
function get_taxonomies($a, $o) { return array('category', 'product_cat'); }
function get_term_meta($id, $key = '', $single = false) { global $TERM_META; if ($key === '') return $TERM_META[$id] ?? array(); $v = $TERM_META[$id][$key] ?? null; return $v === null ? '' : ($single ? $v[0] : $v); }
function update_term_meta($id, $key, $value) { global $TERM_META; $TERM_META[$id][$key] = array($value); return true; }
function delete_term_meta($id, $key) { global $TERM_META; unset($TERM_META[$id][$key]); return true; }
function wp_update_term($id, $tax, $args) { global $TERMS, $TERM_UPDATES; $TERM_UPDATES++; if (isset($args['description'])) $TERMS[$id]->description = $args['description']; return array('term_id' => $id); }
function is_serialized($v) { return false; }
function get_bloginfo($k) { return '6.8'; }
function wp_get_current_user() { return new WP_User(); }
function plugin_basename($f) { return 'zyppia-seo-helper/zyppia-seo-helper.php'; }
function wp_is_application_passwords_available_for_user($u) { return true; }
function wp_parse_url($u, $c = -1) { return $c === -1 ? parse_url($u) : parse_url($u, $c); }
function apply_filters($h, $v) { return $v; }
function wp_json_encode($v) { return json_encode($v); }
$SENT = array(); $REPLY = array('ok' => true, 'message' => 'Connected.');
function wp_remote_post($url, $args) { global $SENT, $REPLY; $SENT[] = array('url' => $url, 'body' => json_decode($args['body'], true)); return array('body' => json_encode($REPLY), 'code' => $REPLY['ok'] ? 200 : 400); }
function wp_remote_retrieve_body($r) { return $r['body']; }
function wp_remote_retrieve_response_code($r) { return $r['code']; }
function wp_update_post($arr, $err) { global $POSTS; $POSTS[$arr['ID']]->post_content = $arr['post_content']; return $arr['ID']; }

require dirname(__DIR__, 2) . '/wordpress/zyppia-seo-helper/zyppia-seo-helper.php';
foreach ($ACTIONS['rest_api_init'] as $fn) { $fn(); }

function call($route, $params) {
	global $ROUTES;
	$r = $ROUTES[$route];
	if (!call_user_func($r['permission_callback'])) { return 'forbidden'; }
	$out = call_user_func($r['callback'], new WP_REST_Request($params));
	return $out instanceof WP_Error ? array('error' => $out->code, 'status' => $out->data['status'] ?? null) : $out;
}

$res = array();
$res['status'] = call('/status', array());
$res['resolve'] = call('/resolve', array('url' => 'https://dxbtravel.com/desert-safari/', 'content' => 1));
$res['resolve_missing'] = call('/resolve', array('url' => 'https://dxbtravel.com/category/x/'));
$res['seo_set'] = call('/seo', array('id' => 7, 'seo_title' => 'Desert Safari Dubai | From AED 99', 'meta_description' => 'Evening safari.', 'noindex' => true, 'schema' => '{"@type":"FAQPage"}'));
$res['seo_read'] = zyppia_seo_read(7);
$res['seo_undo'] = call('/seo', array('id' => 7) + $res['seo_set']['previous']);
$res['seo_after_undo'] = zyppia_seo_read(7);
$md5 = md5('<p>Book a desert safari today.</p>');
$res['content_conflict'] = call('/content', array('id' => 7, 'content' => 'x', 'expect_md5' => 'nope'));
$res['content'] = call('/content', array('id' => 7, 'content' => '<p>New text.</p>', 'expect_md5' => $md5));
$res['content_now'] = get_post(7)->post_content;
$res['restore'] = call('/restore', array('id' => 7, 'backup_key' => $res['content']['backup_key']));
$res['content_restored'] = get_post(7)->post_content;
$res['restore_missing'] = call('/restore', array('id' => 7, 'backup_key' => 'nope'));
$res['raw_meta'] = $META[7];
// categories (taxonomy terms)
$res['term'] = call('/resolve', array('url' => 'https://dxbtravel.com/bags/tote/', 'content' => 1));
$res['term_field'] = call('/resolve', array('id' => 'term:product_cat:12', 'field' => 'bottom_description', 'content' => 1));
$res['term_seo'] = call('/seo', array('id' => 'term:product_cat:12', 'seo_title' => 'Canvas Tote Bag Pakistan | Zwore', 'noindex' => true));
$res['term_seo_read'] = zyppia_seo_read('term:product_cat:12');
$res['term_seo_undo'] = call('/seo', array('id' => 'term:product_cat:12') + $res['term_seo']['previous']);
$res['term_seo_after_undo'] = zyppia_seo_read('term:product_cat:12');
$tmd5 = md5('<p>A tote bag is a large open bag.</p>');
$res['term_content'] = call('/content', array('id' => 'term:product_cat:12', 'content' => '<p>A canvas tote bag in Pakistan.</p>', 'expect_md5' => $tmd5));
$res['term_desc_now'] = get_term(12)->description;
$res['term_restore'] = call('/restore', array('id' => 'term:product_cat:12', 'backup_key' => $res['term_content']['backup_key']));
$res['term_desc_restored'] = get_term(12)->description;
$res['term_field_edit'] = call('/content', array('id' => 'term:product_cat:12', 'field' => 'bottom_description', 'content' => '<p>New bottom.</p>'));
$res['term_field_now'] = get_term_meta(12, 'bottom_description', true);
$res['term_bad_field'] = call('/content', array('id' => 'term:product_cat:12', 'field' => 'order', 'content' => 'x'));
$res['term_updates'] = $TERM_UPDATES;
$res['options'] = $OPTIONS;
$res['allowed'] = array_map('zyppia_seo_connector_ok', array(
	'https://zyppia-seo-connector-1099251542590.us-central1.run.app', 'https://evil.example.com',
	'http://zyppia-seo-connector-1.us-central1.run.app', 'https://zyppia-seo-connector-1.run.app.evil.com'));
$res['connect'] = zyppia_seo_connect('https://zyppia-seo-connector-1.us-central1.run.app/', 'STATE');
$res['sent'] = $SENT;
$res['app_passwords_after_connect'] = array_column(WP_Application_Passwords::$items, 'uuid');
$REPLY = array('ok' => false, 'message' => 'This connect link has expired.');
$failed = zyppia_seo_connect('https://zyppia-seo-connector-1.us-central1.run.app', 'STATE');
$res['connect_failed'] = $failed instanceof WP_Error ? $failed->message : $failed;
$res['app_passwords_after_failure'] = array_column(WP_Application_Passwords::$items, 'uuid');
$CAN = false;
$res['no_rights'] = call('/seo', array('id' => 7, 'seo_title' => 'x'));
echo json_encode($res);
